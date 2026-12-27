import csv
import hashlib
import io
import logging
import math
import os
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any
from uuid import UUID
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.cache import cached_json, scope_fingerprint
from app.core.dependencies import (
    enforce_permission,
    get_authorized_department_ids,
    get_current_user,
)
from app.core.idempotency import idempotency_guard
from app.core.timezone import as_application_time
from app.database.connection import get_db
from app.models.user_employment_history import UserEmploymentHistory
from app.modules.departments.models import Department, UserDepartment
from app.modules.kpi.engine import (
    KPICalculationEngine,
    any_formula_applies_to_period,
    employment_as_of_bulk,
)
from app.modules.kpi.engine_helpers import load_month_targets, standardize_key
from app.modules.kpi.models import (
    KPIFormula,
    KPIPeriod,
    KPIPeriodStatus,
    KPIRecord,
    KpiUploadJob,
    KpiUploadJobStatus,
    PeriodType,
)
from app.modules.kpi.period_ranges import (
    calendar_period_range,
    normalize_calendar_range,
)
from app.modules.kpi.template_style import style_template_workbook
from app.modules.system.kpi_settings import get_kpi_allow_custom_period_upload
from app.modules.targets.models import MetricType
from app.modules.kpi.upload_contract import (
    EMPLOYEE_HEADERS,
    HeaderContract,
    HeaderContractError,
    MetricHeader,
    build_header_contract,
    normalize_header,
)
from app.modules.users.models import User
from app.services.storage_service import storage_service
from app.utils.spreadsheet_safety import safe_spreadsheet_value

logger = logging.getLogger(__name__)
limiter = Limiter(key_func=get_remote_address)
router = APIRouter(prefix="/kpi-uploads", tags=["KPI Excel Uploads"])

MAX_FILE_SIZE = 5 * 1024 * 1024
ALLOWED_EXTENSIONS = {".csv", ".xlsx"}
EDITABLE_PERIOD_STATUSES = {KPIPeriodStatus.OPEN, KPIPeriodStatus.IN_PROGRESS}
# MinIO folder for staged uploads (F6). The background worker
# re-reads the staged file from here; the daily prune sweeps this
# prefix for orphans.
STAGING_FOLDER = "kpi-upload-staging"


class UploadValidationError(ValueError):
    def __init__(self, errors: list[str] | str):
        self.errors = [errors] if isinstance(errors, str) else errors
        super().__init__("KPI workbook validation failed.")


@dataclass(frozen=True)
class ParsedWorkbook:
    headers: list[Any]
    rows: list[tuple[int, list[Any]]]


@dataclass(frozen=True)
class ValidatedUploadRow:
    row_number: int
    email: str
    user: User
    formula: KPIFormula
    task_data: dict[str, float]


def _period_month_range(period: KPIPeriod):
    start_date = as_application_time(period.start_date).date()
    if start_date.day != 1:
        return None
    expected = calendar_period_range(PeriodType.MONTHLY, start_date)
    if as_application_time(period.start_date) != expected.start_inclusive or (
        as_application_time(period.end_date) != expected.end_exclusive
    ):
        return None
    return expected


def _single_month_label(period: KPIPeriod) -> str | None:
    """``"YYYY-MM"`` when the period's covered days sit inside ONE
    Yangon calendar month, else None.

    Works for both end-date styles: a midnight end is already an
    exclusive boundary, a later-in-the-day end includes that day
    (``normalize_calendar_range`` advances it to the next midnight).
    A full-month period also returns its month — callers check
    ``_period_month_range`` first to tell full-month from custom.
    """
    try:
        normalized = normalize_calendar_range(period.start_date, period.end_date)
    except ValueError:
        return None
    start = normalized.start_inclusive
    end_exclusive = normalized.end_exclusive
    if start is None or end_exclusive is None or start >= end_exclusive:
        return None
    last_day = (end_exclusive - timedelta(days=1)).date()
    if (start.year, start.month) != (last_day.year, last_day.month):
        return None
    return start.strftime("%Y-%m")


def _period_range_label(period: KPIPeriod) -> str:
    """Template Date value: period range e.g. 1.12.2026-31.12.2026 (Zenn)."""
    try:
        normalized = normalize_calendar_range(period.start_date, period.end_date)
        start = normalized.start_inclusive
        end_exclusive = normalized.end_exclusive
        last_day = (end_exclusive - timedelta(days=1)).date()
        fmt = lambda d: f"{d.day}.{d.month}.{d.year}"
        return f"{fmt(start)}-{fmt(last_day)}"
    except Exception:
        start = as_application_time(period.start_date)
        return f"{start.day}.{start.month}.{start.year}"


def _assert_importable_period(
    period: KPIPeriod | None, *, allow_custom_period: bool = False
) -> KPIPeriod:
    if period is None or period.is_deleted:
        raise UploadValidationError("Select an available evaluation period.")
    if period.status not in EDITABLE_PERIOD_STATUSES:
        raise UploadValidationError(
            "The selected evaluation period is not open for KPI imports."
        )
    if _period_month_range(period) is None:
        if allow_custom_period and _single_month_label(period) is not None:
            return period
        detail = (
            "The selected evaluation period must sit inside a single "
            "calendar month."
            if allow_custom_period
            else "The selected evaluation period must use complete monthly boundaries."
        )
        raise UploadValidationError(detail)
    return period


async def _resolve_period(
    db: AsyncSession,
    *,
    period_id: UUID | None,
    target_month: str | None,
) -> KPIPeriod:
    allow_custom_period = await get_kpi_allow_custom_period_upload(db)
    if period_id is not None:
        period = await db.get(KPIPeriod, period_id)
        return _assert_importable_period(
            period, allow_custom_period=allow_custom_period
        )

    if target_month is None or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", target_month):
        raise UploadValidationError(
            "Select an evaluation period using its period ID."
        )
    parsed_date = date.fromisoformat(f"{target_month}-01")
    expected = calendar_period_range(PeriodType.MONTHLY, parsed_date)
    candidates = (
        await db.execute(
            select(KPIPeriod).where(
                KPIPeriod.is_deleted.is_(False),
                KPIPeriod.status.in_(EDITABLE_PERIOD_STATUSES),
            )
        )
    ).scalars().all()
    matches = [
        period
        for period in candidates
        if _period_month_range(period) == expected
    ]
    if len(matches) != 1:
        raise UploadValidationError(
            "The selected month must match exactly one open evaluation period."
        )
    return _assert_importable_period(
        matches[0], allow_custom_period=allow_custom_period
    )


async def _resolve_user_formula(
    db: AsyncSession, user: User, period: KPIPeriod, employment=None
) -> KPIFormula | None:
    """Resolve against the SELECTED period itself (the single
    applicability rule) — no date-based period re-derivation, so an
    overlapping neighbour period can no longer poison a download.
    ``employment`` is the bulk-preloaded as-of snapshot (KPI timing
    rule); omitted, the engine resolves it per user."""
    try:
        return await KPICalculationEngine.get_formula_for_period(
            db, user, period, employment
        )
    except ValueError as exc:
        raise UploadValidationError(
            f"KPI formula resolution is ambiguous for {user.email} in the selected period."
        ) from exc


async def _parse_upload_contents(contents: bytes, extension: str) -> ParsedWorkbook:
    """Parse workbook bytes (shared by the request path and the
    background worker, which re-parses the staged file)."""
    if extension not in ALLOWED_EXTENSIONS:
        raise UploadValidationError(
            "Unsupported file format. Upload a .xlsx or .csv file."
        )
    if not contents:
        raise UploadValidationError("The uploaded workbook is empty.")
    if len(contents) > MAX_FILE_SIZE:
        raise UploadValidationError("File exceeds the 5MB upload limit.")

    def parse_file() -> ParsedWorkbook:
        if extension == ".csv":
            return _parse_csv(contents)
        return _parse_xlsx(contents)

    try:
        return await run_in_threadpool(parse_file)
    except UploadValidationError:
        raise
    except (UnicodeDecodeError, csv.Error) as exc:
        raise UploadValidationError("The uploaded file is malformed.") from exc


async def _read_upload_dataframe(file: UploadFile) -> ParsedWorkbook:
    filename = file.filename or ""
    extension = os.path.splitext(filename)[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise UploadValidationError(
            "Unsupported file format. Upload a .xlsx or .csv file."
        )
    file.file.seek(0, os.SEEK_END)
    file_size = file.file.tell()
    await file.seek(0)
    if file_size > MAX_FILE_SIZE:
        raise UploadValidationError("File exceeds the 5MB upload limit.")
    contents = await file.read()
    return await _parse_upload_contents(contents, extension)


def _parse_csv(contents: bytes) -> ParsedWorkbook:
    try:
        rows = list(csv.reader(io.StringIO(contents.decode("utf-8-sig"), newline="")))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise UploadValidationError("The CSV file is malformed or not UTF-8.") from exc
    if not rows:
        raise UploadValidationError("The uploaded file has no header row.")
    return _table_from_rows(rows)


def _xlsx_row_values(cells, headers, row_number: int) -> list[Any]:
    row_values = [cell.value for cell in cells]
    for column_index, cell in enumerate(cells):
        if cell.data_type == "f":
            header = (
                str(headers[column_index])
                if column_index < len(headers) and headers[column_index]
                else get_column_letter(column_index + 1)
            )
            raise UploadValidationError(
                f"Row {row_number} — {header}: formula cells are not supported."
            )
    return row_values


def _parse_xlsx(contents: bytes) -> ParsedWorkbook:
    try:
        workbook = load_workbook(io.BytesIO(contents), data_only=False, read_only=False)
    except (
        BadZipFile,
        InvalidFileException,
        KeyError,
        OSError,
        ParseError,
        ValueError,
    ) as exc:
        raise UploadValidationError("The XLSX file is corrupted or invalid.") from exc
    try:
        if "KPI_Data" not in workbook.sheetnames:
            raise UploadValidationError(
                "The workbook must contain the KPI_Data worksheet."
            )
        worksheet = workbook["KPI_Data"]
        values = list(worksheet.iter_rows(values_only=False))
        if not values:
            raise UploadValidationError("The KPI_Data worksheet is empty.")
        headers = [cell.value for cell in values[0]]
        rows: list[tuple[int, list[Any]]] = []
        for row_number, cells in enumerate(values[1:], start=2):
            row_values = _xlsx_row_values(cells, headers, row_number)
            if any(value is not None and str(value).strip() for value in row_values):
                rows.append((row_number, row_values))
        return ParsedWorkbook(headers=headers, rows=rows)
    finally:
        workbook.close()


def _table_from_rows(rows: list[list[Any]]) -> ParsedWorkbook:
    headers = rows[0]
    parsed_rows = []
    for row_number, row in enumerate(rows[1:], start=2):
        values = row + [None] * max(0, len(headers) - len(row))
        if any(value is not None and str(value).strip() for value in values):
            parsed_rows.append((row_number, values[: len(headers)]))
    return ParsedWorkbook(headers=headers, rows=parsed_rows)


def _validate_headers(
    workbook_headers: list[Any], contract: HeaderContract
) -> tuple[dict[str, int], list[str]]:
    errors: list[str] = []
    header_indexes: dict[str, int] = {}
    for index, raw_header in enumerate(workbook_headers):
        key = normalize_header(raw_header)
        if not key:
            errors.append(f"Column {index + 1}: header is blank.")
        elif key in header_indexes:
            errors.append(
                f"Duplicate column header after normalization: '{raw_header}'."
            )
        else:
            header_indexes[key] = index

    expected_keys = {normalize_header(header) for header in contract.headers}
    optional_keys = {normalize_header("Date"), normalize_header("Off Day"), normalize_header("Level")}
    missing_keys = expected_keys - header_indexes.keys() - optional_keys
    unknown_keys = header_indexes.keys() - expected_keys
    canonical_labels = {
        normalize_header(header): header for header in contract.headers
    }
    errors.extend(
        f"Missing required column: {canonical_labels[key]}."
        for key in sorted(missing_keys)
    )
    errors.extend(
        f"Unknown column: {workbook_headers[header_indexes[key]]}."
        for key in sorted(unknown_keys)
    )
    if errors:
        return header_indexes, errors
    return header_indexes, []


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or _is_empty(value):
        return None
    text = str(value).strip().translate(
        str.maketrans("၀၁၂၃၄၅၆၇၈၉", "0123456789")
    )
    try:
        number = float(Decimal(text))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _read_upload_metrics(
    row_number: int,
    email: str,
    values: list[Any],
    header_indexes: dict[str, int],
    metric_by_key: dict[str, MetricHeader],
    applicable_keys: frozenset[str],
    negative_allowed_keys: frozenset[str] = frozenset(),
) -> tuple[dict[str, float], list[str]]:
    task_data: dict[str, float] = {}
    errors: list[str] = []
    for key, field in metric_by_key.items():
        column_index = header_indexes[key]
        value = values[column_index] if column_index < len(values) else None
        if key not in applicable_keys:
            if not _is_empty(value):
                errors.append(
                    f"Row {row_number} — Email '{email}', {field.label}: "
                    "this KPI field does not apply to the employee's formula."
                )
            continue
        number = _finite_number(value)
        if number is None:
            safe_value = repr(value)[:60]
            errors.append(
                f"Row {row_number} — Email '{email}', {field.label}: "
                f"must be a finite number (received {safe_value})."
            )
            continue
        if number < 0 and key not in negative_allowed_keys:
            # Counts and percentages cannot be negative (deduction
            # counts included). Currency actuals may be — the caller
            # passes those keys in negative_allowed_keys. No upper
            # cap: TARGET over-achievement is legitimate.
            errors.append(
                f"Row {row_number} — Email '{email}', {field.label}: "
                f"must not be negative (received {number:g})."
            )
            continue
        task_data[key] = number
    return task_data, errors


async def _build_upload_rows(
    workbook: ParsedWorkbook | Any,
    db: AsyncSession,
    current_user: User,
    period: KPIPeriod,
) -> tuple[list[ValidatedUploadRow], list[str]]:
    return await _build_period_upload_rows(workbook, db, current_user, period)


async def _load_upload_formula_context(db, users, period):
    formulas_by_user: dict[UUID, KPIFormula] = {}
    contracts_by_user: dict[UUID, frozenset[str]] = {}
    # KPI timing rule: employment as of the period start for the
    # whole scope in ONE history query (statement count stays flat).
    employment_by_user = await employment_as_of_bulk(
        db, users, as_application_time(period.start_date).date()
    )
    for user in users:
        try:
            formula = await _resolve_user_formula(
                db, user, period, employment_by_user.get(user.id)
            )
        except UploadValidationError:
            continue
        if formula is None:
            continue
        formulas_by_user[user.id] = formula
        try:
            contracts_by_user[user.id] = frozenset(
                field.key
                for field in build_header_contract([formula]).metric_headers
            )
        except HeaderContractError as exc:
            raise UploadValidationError(str(exc)) from exc
    try:
        contract = build_header_contract(list(formulas_by_user.values()))
    except HeaderContractError as exc:
        raise UploadValidationError(str(exc)) from exc
    return formulas_by_user, contracts_by_user, contract


def _formula_target_categories(formula) -> list[str]:
    """TARGET category display names of a formula, deduped."""
    names: list[str] = []
    seen: set[str] = set()
    for category in getattr(formula, "categories", None) or []:
        if not isinstance(category, dict):
            continue
        if str(category.get("evaluation_type", "DEDUCTION")).upper() != "TARGET":
            continue
        name = str(category.get("name") or "").strip()
        key = standardize_key(name)
        if name and key not in seen:
            seen.add(key)
            names.append(name)
    return names


async def _check_upload_targets(db, formulas, period):
    """TARGET target-row guard (correctness first, block — never warn).

    The engine scores a TARGET category 0.0 when no ACTIVE target row
    matches (department+month, name match via standardize_key, a
    department row beating a company-wide one). Uploading into that
    state silently zeroes every employee, so a missing, duplicated,
    or non-positive target blocks the upload with the category names
    listed. Only formulas actually resolved for scoped employees are
    checked, and only when a TARGET category exists at all.

    Returns (errors, negative_allowed_by_formula): the second maps a
    formula id to the metric keys whose actual may be negative
    (CURRENCY targets only — counts/percentages may not).
    """
    formulas_with_targets = [
        (formula, names)
        for formula in {formula.id: formula for formula in formulas}.values()
        if (names := _formula_target_categories(formula))
    ]
    if not formulas_with_targets:
        return [], {}

    # Same month derivation the engine scores with.
    month = as_application_time(period.start_date).strftime("%Y-%m")
    department_ids = {formula.department_id for formula, _ in formulas_with_targets}
    targets_by_department = {
        dept_id: [
            target
            for target in await load_month_targets(db, dept_id, month)
            if not getattr(target, "is_deleted", False)
            and getattr(
                getattr(target, "status", None),
                "value",
                getattr(target, "status", None),
            )
            == "ACTIVE"
        ]
        for dept_id in department_ids
    }
    department_names = await _department_names_for_formulas(db, department_ids)

    errors: list[str] = []
    reported: set[tuple[Any, str]] = set()
    negative_allowed_by_formula: dict[UUID, frozenset[str]] = {}
    for formula, names in formulas_with_targets:
        dept_id = formula.department_id
        targets = targets_by_department[dept_id]
        dept_label = department_names.get(dept_id) or "the department"
        allowed: set[str] = set()
        for name in names:
            std_name = standardize_key(name)
            dept_rows = [
                target
                for target in targets
                if target.department_id == dept_id
                and standardize_key(target.name) == std_name
            ]
            global_rows = [
                target
                for target in targets
                if target.department_id is None
                and standardize_key(target.name) == std_name
            ]
            # Engine precedence: a department row beats a company-wide
            # one, so one of each is NOT a duplicate.
            rows = dept_rows or global_rows
            scope = "department" if dept_rows else "company-wide"
            if not rows:
                problem = (
                    f"TARGET category '{name}' (department {dept_label}, "
                    f"month {month}) has no active target row — create the "
                    "target before uploading, or every employee scores 0 for it."
                )
            elif len(rows) > 1:
                problem = (
                    f"TARGET category '{name}' (department {dept_label}, "
                    f"month {month}) has {len(rows)} active {scope} target "
                    "rows — remove the duplicate so scoring is unambiguous."
                )
            elif not rows[0].target_value or rows[0].target_value <= 0:
                problem = (
                    f"TARGET category '{name}' (department {dept_label}, "
                    f"month {month}) has a target value of 0 or less — set a "
                    "positive target before uploading, or every employee "
                    "scores 0 for it."
                )
            else:
                problem = None
                metric_type = getattr(
                    getattr(rows[0], "metric_type", None),
                    "value",
                    getattr(rows[0], "metric_type", None),
                )
                if str(metric_type).upper() == MetricType.CURRENCY.value:
                    allowed.add(normalize_header(name))
            if problem and (dept_id, std_name) not in reported:
                reported.add((dept_id, std_name))
                errors.append(problem)
        negative_allowed_by_formula[formula.id] = frozenset(allowed)
    return errors, negative_allowed_by_formula


async def _validate_period_upload_row(
    row_number,
    values,
    metadata_indexes,
    user_by_email,
    formulas_by_user,
    period,
    db,
    header_indexes,
    metric_by_key,
    contracts_by_user,
    negative_allowed_by_formula=None,
):
    email_value = values[metadata_indexes["email"]]
    email = (
        str(email_value).strip().casefold()
        if isinstance(email_value, str)
        else ""
    )
    if not email:
        return None, f"Row {row_number} — Email: a non-empty email is required."
    user = user_by_email.get(email)
    if user is None:
        return None, (
            f"Row {row_number} — Email '{email}': active employee was not found "
            "in your authorized departments."
        )
    formula = formulas_by_user.get(user.id)
    if formula is None:
        return None, (
            f"Row {row_number} — Email '{email}': no active KPI formula is assigned "
            "for the selected period."
        )
    existing_record = (
        await db.execute(
            select(KPIRecord).where(
                KPIRecord.user_id == user.id,
                KPIRecord.kpi_period_id == period.id,
                KPIRecord.is_deleted.is_(False),
            )
        )
    ).scalars().first()
    if existing_record and (existing_record.is_frozen or existing_record.is_overridden):
        return None, (
            f"Row {row_number} — Email '{email}': the existing KPI record is frozen "
            "or overridden and cannot be recalculated."
        )
    task_data, metric_errors = _read_upload_metrics(
        row_number,
        email,
        values,
        header_indexes,
        metric_by_key,
        contracts_by_user[user.id],
        (negative_allowed_by_formula or {}).get(formula.id, frozenset()),
    )
    if metric_errors:
        return None, metric_errors
    return ValidatedUploadRow(
        row_number=row_number,
        email=email,
        user=user,
        formula=formula,
        task_data=task_data,
    ), None


async def _build_period_upload_rows(
    workbook: ParsedWorkbook,
    db: AsyncSession,
    current_user: User,
    period: KPIPeriod,
) -> tuple[list[ValidatedUploadRow], list[str]]:
    errors: list[str] = []
    department_ids = await get_authorized_department_ids(db, current_user)
    users = await _scoped_users_for_period(db, department_ids, period)
    user_by_email = {
        str(user.email).strip().casefold(): user
        for user in users
        if user.email
    }
    formulas_by_user, contracts_by_user, contract = await _load_upload_formula_context(
        db, users, period
    )
    target_errors, negative_allowed_by_formula = await _check_upload_targets(
        db, list(formulas_by_user.values()), period
    )
    errors.extend(target_errors)

    header_indexes, header_errors = _validate_headers(workbook.headers, contract)
    errors.extend(header_errors)
    if not workbook.rows:
        errors.append("The workbook contains no data rows.")
    if header_errors:
        return [], errors

    metadata_indexes = {
        key: header_indexes[key]
        for header in EMPLOYEE_HEADERS
        for key in (normalize_header(header),)
        if key in header_indexes
    }
    metric_by_key = {
        field.key: field for field in contract.metric_headers
    }
    seen_emails: set[str] = set()
    validated_rows: list[ValidatedUploadRow] = []

    for row_number, values in workbook.rows:
        email_value = values[metadata_indexes["email"]]
        email = (
            str(email_value).strip().casefold()
            if isinstance(email_value, str)
            else ""
        )
        if not email:
            errors.append(f"Row {row_number} — Email: a non-empty email is required.")
            continue
        if email in seen_emails:
            errors.append(f"Row {row_number} — Email '{email}': duplicate employee row.")
            continue
        seen_emails.add(email)
        row, row_errors = await _validate_period_upload_row(
            row_number,
            values,
            metadata_indexes,
            user_by_email,
            formulas_by_user,
            period,
            db,
            header_indexes,
            metric_by_key,
            contracts_by_user,
            negative_allowed_by_formula,
        )
        if isinstance(row_errors, list):
            errors.extend(row_errors)
        elif row_errors:
            errors.append(row_errors)
        if row:
            validated_rows.append(row)
    return validated_rows, errors




def _scoped_active_users_statement(
    department_ids: set[str] | User | None,
    authorized_department_ids: set[str] | None = None,
):
    if hasattr(department_ids, "role"):
        department_ids = authorized_department_ids
    statement = select(User).options(
        selectinload(User.user_departments).selectinload(UserDepartment.department),
        selectinload(User.position),
    ).where(User.is_active.is_(True), User.is_deleted.is_(False))
    if department_ids is not None:
        database_department_ids = [UUID(department_id) for department_id in department_ids]
        statement = statement.where(
            User.id.in_(
                select(UserDepartment.user_id).where(
                    UserDepartment.department_id.in_(database_department_ids),
                    UserDepartment.is_deleted.is_(False),
                )
            )
        )
    return statement.order_by(func.lower(User.email))


async def _scoped_users_for_period(
    db: AsyncSession, department_ids: set[str] | None, period: KPIPeriod
) -> list[User]:
    """Upload/template scope for one period (Zenn, 2026-12-15): an
    employee transferred mid-period may be uploaded by BOTH the old
    and the new department admin for that period. Scope therefore
    includes employees whose LIVE department is in scope OR whose
    employment AS OF the period start was in scope. Formula
    resolution stays as-of either way (old department formula)."""
    users = (
        await db.execute(_scoped_active_users_statement(department_ids))
    ).scalars().unique().all()
    if department_ids is None:
        return list(users)
    database_department_ids = [UUID(department_id) for department_id in department_ids]
    known_ids = {user.id for user in users}
    # Candidates: anyone whose history touches a scoped department.
    # If their as-of department is in scope, that department appears
    # as some row's old/new department, so this catches them all;
    # the as-of resolution below makes the final call.
    candidate_ids = (
        await db.execute(
            select(UserEmploymentHistory.user_id)
            .where(
                or_(
                    UserEmploymentHistory.old_department_id.in_(
                        database_department_ids
                    ),
                    UserEmploymentHistory.new_department_id.in_(
                        database_department_ids
                    ),
                ),
                UserEmploymentHistory.user_id.is_not(None),
            )
            .distinct()
        )
    ).scalars().all()
    extra_ids = [user_id for user_id in candidate_ids if user_id not in known_ids]
    if not extra_ids:
        return list(users)
    candidates = (
        await db.execute(
            select(User)
            .options(
                selectinload(User.user_departments).selectinload(
                    UserDepartment.department
                ),
                selectinload(User.position),
            )
            .where(
                User.id.in_(extra_ids),
                User.is_active.is_(True),
                User.is_deleted.is_(False),
            )
        )
    ).scalars().unique().all()
    if not candidates:
        return list(users)
    employment_by_user = await employment_as_of_bulk(
        db, candidates, as_application_time(period.start_date).date()
    )
    merged = list(users) + [
        candidate
        for candidate in candidates
        if employment_by_user[candidate.id].department_id is not None
        and str(employment_by_user[candidate.id].department_id) in department_ids
    ]
    merged.sort(key=lambda user: str(user.email or "").lower())
    return merged


def _visible_department_name(
    user: User, department_ids: set[str] | None
) -> str | None:
    for membership in user.user_departments or []:
        if membership.is_deleted:
            continue
        if (
            department_ids is not None
            and str(membership.department_id) not in department_ids
        ):
            continue
        if membership.department is not None:
            return membership.department.name
    return None


def _user_metadata(
    user: User, department_ids: set[str] | None, employment=None, period=None, off_day: str = ""
) -> dict[str, str]:
    memberships = [
        membership
        for membership in (user.user_departments or [])
        if not membership.is_deleted
        and (
            department_ids is None
            or str(membership.department_id) in department_ids
        )
    ]
    metadata = {
        "Email": str(user.email),
        "Employee Name": f"{user.first_name} {user.last_name}".strip(),
        "Department": _visible_department_name(user, department_ids) or "N/A",
        "Position": (user.position.name if user.position else "N/A").upper(),
        "Level": memberships[0].user_level if memberships else "N/A",
        "Date": _period_range_label(period) if period is not None else "",
        "Off Day": off_day,
    }
    # KPI timing rule: the template row describes the employee as of
    # the period start (the state their formula resolved from), so a
    # mid-period transfer/promotion shows the old department /
    # position / level for that period.
    if employment is not None:
        if employment.department_name and (
            department_ids is None
            or str(employment.department_id) in department_ids
        ):
            metadata["Department"] = employment.department_name
        if employment.position_name:
            metadata["Position"] = employment.position_name.upper()
        if employment.user_level:
            metadata["Level"] = employment.user_level
    return metadata


async def list_import_periods(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    enforce_permission(current_user, "kpi.upload")
    periods = (
        await db.execute(
            select(KPIPeriod)
            .where(
                KPIPeriod.is_deleted.is_(False),
                KPIPeriod.status.in_(EDITABLE_PERIOD_STATUSES),
            )
            .order_by(KPIPeriod.start_date.desc(), KPIPeriod.id)
        )
    ).scalars().all()
    allow_custom_period = await get_kpi_allow_custom_period_upload(db)
    items = []
    for period in periods:
        month_range = _period_month_range(period)
        if month_range is not None:
            month = month_range.start_inclusive.strftime("%Y-%m")
        elif allow_custom_period:
            # Custom period inside one calendar month: the month is
            # unambiguous (start and last day share it).
            month = _single_month_label(period)
            if month is None:
                continue
        else:
            continue
        items.append(
            {"id": str(period.id), "label": period.label, "month": month}
        )
    return items


@router.get("/periods", summary="List evaluation periods available for KPI import")
@limiter.limit("30/minute")
async def get_import_periods(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    async def _load_periods():
        return await list_import_periods(db, current_user)

    return await cached_json(
        "import-periods", scope_fingerprint(current_user), 60, _load_periods
    )


@router.get("/export-template", summary="Download the official KPI import template")
@limiter.limit("60/minute")
async def export_kpi_template(
    request: Request,
    period_id: UUID = Query(...),
    off_days: str = Query(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    enforce_permission(current_user, "report.export")
    import re as _re
    off_day_text = ", ".join(sorted({x.strip() for x in off_days.split(",") if _re.fullmatch(r"\d{4}-\d{2}-\d{2}", x.strip())}))
    try:
        period = _assert_importable_period(
            await db.get(KPIPeriod, period_id),
            allow_custom_period=await get_kpi_allow_custom_period_upload(db),
        )
        department_ids = await get_authorized_department_ids(db, current_user)
        users = await _scoped_users_for_period(db, department_ids, period)
        # Super Admin hidden from non-SA template rows (Zenn).
        if getattr(current_user.role, "name", "") != "Super Admin":
            users = [
                u for u in users
                if getattr(getattr(u, "role", None), "name", "") != "Super Admin"
            ]
        if not users:
            raise UploadValidationError(
                "No active employees are in scope for this period, so the template would list nobody. "
                "Check that the employees are active in departments you can access."
            )
        formulas_by_user = {}
        employment_by_user = await employment_as_of_bulk(
            db, users, as_application_time(period.start_date).date()
        )
        # Memoize by employment targeting: employees sharing
        # department/level/position resolve to the same formula, so
        # resolve once per distinct targeting instead of per user
        # (sequential per-user queries over Neon were the long wait).
        _formula_cache: dict = {}
        # Explicit per-user assignments must never share a cached
        # resolution: bulk-load assigned user ids for this period.
        from sqlalchemy import select as _select

        from app.modules.kpi.models import KPIAssignment as _KPIAssignment

        _assigned_ids = set(
            (
                await db.execute(
                    _select(_KPIAssignment.user_id).where(
                        _KPIAssignment.kpi_period_id == period.id,
                        _KPIAssignment.is_deleted == False,
                    )
                )
            )
            .scalars()
            .all()
        )
        for user in users:
            emp = employment_by_user.get(user.id)
            cache_key = (
                str(getattr(emp, "department_id", None)),
                getattr(emp, "user_level", None),
                str(getattr(emp, "position_id", None)),
                getattr(emp, "position_name", None),
                getattr(user, "region_town", None),
                str(user.id) if user.id in _assigned_ids else "",
            )
            if cache_key not in _formula_cache:
                _formula_cache[cache_key] = await _resolve_user_formula(
                    db, user, period, emp
                )
            formula = _formula_cache[cache_key]
            if formula is not None:
                formulas_by_user[user.id] = formula
        if not formulas_by_user:
            # Split the old blanket "no effective user" message by
            # its actual cause (formula side vs employee side).
            if not await any_formula_applies_to_period(db, period, department_ids):
                raise UploadValidationError(
                    "No KPI formula applies to this period yet. Link a formula to this period "
                    "(open the formula and link this period), then download the template again."
                )
            # Exact diagnosis, no guessing: name each employee's
            # targeting state so the mismatch is visible in the toast.
            details = []
            for user in users[:5]:
                emp = employment_by_user.get(user.id)
                details.append(
                    f"{user.email}: dept={getattr(emp, 'department_name', None) or getattr(emp, 'department_id', None)} "
                    f"level={getattr(emp, 'user_level', None)} "
                    f"position={getattr(emp, 'position_name', None)} "
                    f"region={getattr(user, 'region_town', None)}"
                )
            raise UploadValidationError(
                "Formulas apply to this period, but none match: "
                + "; ".join(details)
                + ". Check formula department/level/position/region against these."
            )
        try:
            contract = build_header_contract(list(formulas_by_user.values()))
        except HeaderContractError as exc:
            raise UploadValidationError(str(exc)) from exc

        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "KPI_Data"
        worksheet.append(contract.headers)
        # Employees with a department in scope but no applicable
        # formula are skipped from the template — report them below
        # instead of silently continuing. Accounts with no department
        # membership (e.g. a bare Super Admin) were never going to be
        # scored, so they are not reported.
        skipped_users = [
            user
            for user in users
            if user.id not in formulas_by_user
            and any(
                not membership.is_deleted
                and (
                    department_ids is None
                    or str(membership.department_id) in department_ids
                )
                for membership in (user.user_departments or [])
            )
        ]
        for user in users:
            if user.id not in formulas_by_user:
                continue
            metadata = _user_metadata(
                user, department_ids, employment_by_user.get(user.id), period, off_day_text
            )
            worksheet.append(
                [safe_spreadsheet_value(metadata.get(header, None)) if header in EMPLOYEE_HEADERS else None
                 for header in contract.headers]
            )
        if skipped_users:
            # Never silently drop employees from the template: name
            # them on a Warnings sheet (the parser reads KPI_Data by
            # name, so round-trip is unaffected) and count them in a
            # response header the UI can surface.
            warnings_sheet = workbook.create_sheet("Warnings")
            warnings_sheet.append(["Employees not included in this template"])
            warnings_sheet.append([*EMPLOYEE_HEADERS, "Reason"])
            for user in skipped_users:
                metadata = _user_metadata(user, department_ids, off_day=off_day_text)
                warnings_sheet.append(
                    [
                        safe_spreadsheet_value(metadata.get(header, None))
                        for header in EMPLOYEE_HEADERS
                    ]
                    + ["No applicable KPI formula for the selected period."]
                )
        style_template_workbook(workbook, worksheet, contract)
        output = io.BytesIO()
        workbook.save(output)
        workbook.close()
        output.seek(0)
        return StreamingResponse(
            output,
            headers={
                "Content-Disposition": 'attachment; filename="KPI_Master_Template.xlsx"',
                "X-Skipped-Employees-Count": str(len(skipped_users)),
            },
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except UploadValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "validation_error", "errors": exc.errors},
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to generate KPI upload template.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "processing_error",
                "message": (
                    "The server could not generate the template "
                    f"({type(exc).__name__}). Check the server log."
                ),
            },
        ) from None


async def _department_names_for_formulas(db, department_ids) -> dict:
    """One SELECT for the distinct departments an upload's formulas
    target (usually one), so the record snapshots don't re-query
    the same department name per row (F6 profile win)."""
    ids = [dept_id for dept_id in department_ids if dept_id is not None]
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(Department.id, Department.name).where(Department.id.in_(ids))
        )
    ).all()
    return {row[0]: row[1] for row in rows}


def _job_to_response(job: KpiUploadJob) -> dict:
    """Poll shape for one upload job (status is lowercase on the
    wire; the DB stores the UPPER value)."""
    return {
        "job_id": str(job.id),
        "status": job.status.lower(),
        "rows_total": job.rows_total,
        "rows_processed": job.rows_processed,
        "period_id": str(job.period_id) if job.period_id else None,
        "period_label": job.period_label,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "error_detail": job.error_detail,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


def _is_super_admin(user: User) -> bool:
    return bool(user.role and user.role.name == "Super Admin")


@router.post(
    "/monthly-data",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(idempotency_guard)],
)
@limiter.limit("3/minute")
async def upload_monthly_kpi_data(
    request: Request,
    file: UploadFile = File(...),
    period_id: Annotated[UUID | None, Form()] = None,
    target_month: Annotated[str | None, Form()] = None,
    preview_hash: Annotated[str | None, Form()] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    enforce_permission(current_user, "kpi.upload")
    try:
        workbook = await _read_upload_dataframe(file)
        period = await _resolve_period(
            db, period_id=period_id, target_month=target_month
        )
        # M1 (perf re-audit): enqueue does NOT validate rows. The old
        # path ran _build_upload_rows here — ~4 stmts per scoped user
        # (formula resolution) + 1 per file row — then the worker ran
        # the same validation again, so a large department could never
        # see its 202 inside the 15 s web abort (~910 stmts ≈ 7 min
        # for 200 users + 100 rows). 202 now means "accepted,
        # validating": row validation happens once, in the worker, and
        # validation failures surface as job FAILED + error_detail
        # (the job-status polling the client already uses). Only the
        # cheap structural checks stay here: parse errors (malformed /
        # empty / oversize / unsupported) and period resolution.
        # rows_total is the parsed data-row count at enqueue; the
        # worker corrects it to the validated-row count on success.
        if not workbook.rows:
            raise UploadValidationError("The workbook contains no data rows.")
        # Double-confirm enforcement (Cyber FAIL fix): when a
        # preview_hash is supplied it must match current data;
        # stale/tampered hash -> 409, re-preview required.
        if preview_hash is not None:
            from app.modules.kpi.upload_preview import preview_hash as _ph

            headers = [str(h or "").strip() for h in workbook.headers]
            email_idx = next(
                (i for i, h in enumerate(headers) if h.casefold() == "email"), None
            )
            incoming = {}
            if email_idx is not None:
                for _rn, row in workbook.rows:
                    email = str(row[email_idx] or "").strip().casefold()
                    if email:
                        incoming[email] = {
                            headers[i]: row[i]
                            for i in range(len(headers))
                            if i != email_idx and headers[i]
                        }
            records = (
                await db.execute(
                    select(KPIRecord).where(KPIRecord.kpi_period_id == period.id)
                )
            ).scalars().all()
            existing = {}
            for record in records:
                user = await db.get(User, record.user_id) if record.user_id else None
                if user is not None and user.email.casefold() in incoming:
                    existing[user.email.casefold()] = incoming[user.email.casefold()]
            if _ph(str(period.id), incoming, existing) != preview_hash:
                raise HTTPException(
                    status_code=409,
                    detail="Data changed since preview. Preview again before confirming.",
                )
        valid_rows_count = len(workbook.rows)

        # Tx-1 (F6): stage the file to MinIO, insert the QUEUED job,
        # commit, return 202. The engine runs in the background — the
        # request never blocks on the import. The worker re-parses
        # and validates the staged file (never trusting any enqueue
        # snapshot for execution).
        await file.seek(0)
        file_bytes = await file.read()
        content_hash = hashlib.sha256(file_bytes).hexdigest()
        await file.seek(0)
        content_type = file.content_type or (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            if (file.filename or "").lower().endswith(".xlsx")
            else "text/csv"
        )
        object_key = await storage_service.upload_file(
            file, folder=STAGING_FOLDER, content_type=content_type
        )
        owner_name = (
            f"{current_user.first_name} {current_user.last_name}".strip()
            or current_user.email
        )
        job = KpiUploadJob(
            owner_id=current_user.id,
            owner_name=owner_name,
            status=KpiUploadJobStatus.QUEUED.value,
            source_object_key=object_key,
            source_filename=file.filename or "upload",
            file_size_bytes=len(file_bytes),
            content_hash=content_hash,
            period_id=period.id,
            period_label=period.label,
            rows_total=valid_rows_count,
        )
        db.add(job)
        await db.commit()
        return {
            "job_id": str(job.id),
            "status": "queued",
            "status_url": f"{request.url.path}/jobs/{job.id}",
            "rows_total": valid_rows_count,
            "period_label": period.label,
        }
    except UploadValidationError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "validation_error", "errors": exc.errors},
        ) from exc
    except HTTPException:
        # Storage 503 (MinIO down) etc.: re-raise as-is, no job row.
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        logger.exception("KPI workbook upload enqueue failed unexpectedly.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "processing_error",
                "message": "The server could not process this file. Please try again.",
            },
        ) from None


@router.get("/monthly-data/jobs")
async def list_upload_jobs(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Own upload jobs, newest first (Super Admin sees all). No
    rate limit — the Frontend polls the detail endpoint, and the
    list is the history view."""
    enforce_permission(current_user, "kpi.upload")
    conditions = [KpiUploadJob.is_deleted.is_(False)]
    if not _is_super_admin(current_user):
        conditions.append(KpiUploadJob.owner_id == current_user.id)
    total = (
        await db.execute(
            select(func.count()).select_from(KpiUploadJob).where(*conditions)
        )
    ).scalar_one()
    jobs = (
        await db.execute(
            select(KpiUploadJob)
            .where(*conditions)
            .order_by(KpiUploadJob.created_at.desc(), KpiUploadJob.id.desc())
            .offset(offset)
            .limit(limit)
        )
    ).scalars().all()
    return {"jobs": [_job_to_response(job) for job in jobs], "total": total}


@router.get("/monthly-data/jobs/{job_id}")
async def get_upload_job(
    job_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """One upload job. Not the owner and not a Super Admin → 404
    (the job's existence is not leaked). No rate limit — the
    Frontend polls this every 2s while QUEUED/RUNNING."""
    enforce_permission(current_user, "kpi.upload")
    job = await db.get(KpiUploadJob, job_id)
    if job is None or (
        job.owner_id != current_user.id and not _is_super_admin(current_user)
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Upload job not found.",
        )
    return _job_to_response(job)


_PREVIEW_DETAIL_CACHE: dict = {}


@router.get("/monthly-data/preview/detail")
async def preview_detail_excel(
    period_id: UUID = Query(...),
    current_user: User = Depends(get_current_user),
):
    enforce_permission(current_user, "kpi.upload")
    entry = _PREVIEW_DETAIL_CACHE.get((str(current_user.id), str(period_id)))
    if entry is None:
        raise HTTPException(
            status_code=404,
            detail="No preview detail yet. Run Import Preview first, then open detail.",
        )
    from app.modules.kpi.upload_detail_excel import build_detail_workbook

    result, incoming = entry
    content = build_detail_workbook(result, incoming)
    return StreamingResponse(
        io.BytesIO(content),
        headers={"Content-Disposition": 'attachment; filename="Import-Detail.xlsx"'},
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.post("/monthly-data/preview")
@limiter.limit("10/minute")
async def preview_monthly_kpi_data(
    request: Request,
    file: UploadFile = File(...),
    period_id: Annotated[UUID | None, Form()] = None,
    target_month: Annotated[str | None, Form()] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Duplicate/update preview (Zenn double-confirm). Parses the
    workbook, compares rows against existing period records, and
    returns NEW / IDENTICAL (already filled) / CHANGED + hash.
    Nothing is applied here; confirm re-uploads with preview_hash."""
    from app.modules.kpi.upload_preview import classify_rows, preview_hash

    enforce_permission(current_user, "kpi.upload")
    workbook = await _read_upload_dataframe(file)
    period = await _resolve_period(db, period_id=period_id, target_month=target_month)
    headers = [str(h or "").strip() for h in workbook.headers]
    email_idx = next(
        (i for i, h in enumerate(headers) if h.casefold() == "email"), None
    )
    if email_idx is None:
        raise HTTPException(status_code=400, detail="Missing Email column.")
    incoming: dict[str, dict] = {}
    incorrect: list[dict] = []
    for _row_no, row in workbook.rows:
        email = str(row[email_idx] or "").strip().casefold()
        if not email:
            incorrect.append({
                "row": _row_no, "email": "",
                "reason_en": "Missing email.",
                "reason_my": "Email မပါပါ။",
            })
            continue
        if "@" not in email:
            incorrect.append({
                "row": _row_no, "email": email,
                "reason_en": "Invalid email.",
                "reason_my": "Email မှားနေပါသည်။",
            })
            continue
        if email in incoming:
            incorrect.append({
                "row": _row_no, "email": email,
                "reason_en": "Duplicate email row.",
                "reason_my": "Email ထပ်နေပါသည်။",
            })
            continue
        incoming[email] = {
            headers[i]: row[i]
            for i in range(len(headers))
            if i != email_idx and headers[i]
        }
    records = (
        await db.execute(
            select(KPIRecord).where(KPIRecord.kpi_period_id == period.id)
        )
    ).scalars().all()
    existing_emails = set()
    for record in records:
        user = await db.get(User, record.user_id) if record.user_id else None
        if user is not None:
            existing_emails.add(user.email.casefold())
    existing = {email: incoming[email] for email in existing_emails if email in incoming}
    # Existing record with same incoming values = already filled;
    # field-level old values are not stored on records, so changed
    # detection uses record existence + preview hash freshness.
    result = classify_rows(incoming, existing)
    _PREVIEW_DETAIL_CACHE[(str(current_user.id), str(period.id))] = (result, incoming)
    return {
        **result,
        "incorrect": incorrect,
        "preview_hash": preview_hash(str(period.id), incoming, existing),
        "period_label": period.label,
        "already_filled": bool(result["identical"]) and not result["new"],
        "detail_url": f"/api/v1/kpi-uploads/monthly-data/preview/detail?period_id={period.id}",
    }
