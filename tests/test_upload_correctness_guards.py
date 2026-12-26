"""Upload correctness guards (Suggestions Batch 1, 2026-12-15).

M1 contract: row validation runs in the worker, so a blocked upload
returns 202 + a QUEUED job at enqueue; the pickup then fails the job
with error_code validation_error carrying the same named errors, and
zero KPI records are written.

1. TARGET target check: a missing / duplicated / non-positive target
   row blocks the upload with the category names listed (the engine
   would otherwise score everyone 0 silently).
2. Range validation: negative count/percentage actuals and negative
   deduction counts are rejected with a row/column error; currency
   actuals may be negative; no upper cap (over-achievement).
3. Template export reports employees skipped for having no
   applicable formula (Warnings sheet + X-Skipped-Employees-Count).
"""

import asyncio
import io
from datetime import UTC, date
from unittest.mock import patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from openpyxl import Workbook, load_workbook
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.future import select

from app.core.dependencies import get_current_user
from app.database.connection import Base, get_db
from app.modules.departments.models import Department, UserDepartment
from app.modules.kpi.models import (
    FormulaScope,
    FormulaStatus,
    KPIAssignment,
    KPIFormula,
    KPIFormulaPeriod,
    KPIHistory,
    KPIPeriod,
    KPIPeriodStatus,
    KPIRecord,
    KPIScoringRuleItem,
    KpiUploadJob,
    PeriodType,
)
from app.modules.kpi.period_ranges import calendar_period_range
from app.modules.kpi import upload_jobs as upload_jobs_module
from app.modules.kpi import upload_router as upload_router_module
from app.modules.kpi.upload_jobs import run_kpi_upload_pickup
from app.modules.kpi.upload_router import limiter, router
from app.modules.targets.models import MetricType, Target, TargetStatus
from app.models.system import SystemSetting
from app.modules.tasks.models.task import Task
from app.modules.tasks.models.task_review import TaskReview
from app.modules.users.models import Permission, Position, Role, RolePermission, User
from app.models.user_employment_history import UserEmploymentHistory

TABLES = [
    Department.__table__,
    UserDepartment.__table__,
    Role.__table__,
    Position.__table__,
    User.__table__,
    KPIFormula.__table__,
    KPIFormulaPeriod.__table__,
    KPIPeriod.__table__,
    KPIAssignment.__table__,
    KPIRecord.__table__,
    KPIHistory.__table__,
    KPIScoringRuleItem.__table__,
    Task.__table__,
    TaskReview.__table__,
    KpiUploadJob.__table__,
    Permission.__table__,
    RolePermission.__table__,
    SystemSetting.__table__,
    Target.__table__,
    UserEmploymentHistory.__table__,
]

HEADERS = [
    "Email",
    "Employee Name",
    "Department",
    "Position",
    "Level",
    "Late Arrival",
    "Sales",
]


class _FakeStorage:
    def __init__(self):
        self.objects = {}

    async def upload_file(self, file, folder="evidence", *, content_type=None):
        await file.seek(0)
        data = await file.read()
        key = f"{folder}/{uuid4()}.xlsx"
        self.objects[key] = data
        return key

    async def download_file(self, object_name):
        return self.objects[object_name]

    async def delete_file(self, object_name):
        self.objects.pop(object_name, None)


async def _setup(tmp_path, *, targets=(), with_noformula_employee=True):
    """One department, a TARGET+DEDUCTION formula, two L2 employees
    (formula applies) and optionally one L1 employee (no formula)."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'guards.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync_connection: Base.metadata.create_all(
                sync_connection, tables=TABLES
            )
        )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    current_month = date.today().replace(day=1)
    month_label = current_month.strftime("%Y-%m")
    async with session_factory() as db:
        department = Department(name="Alpha")
        admin_role = Role(name="Super Admin")
        employee_role = Role(name="Department User")
        db.add_all([department, admin_role, employee_role])
        await db.flush()

        position = Position(name="Executive", department_id=department.id)
        admin = User(
            email="admin@example.test",
            hashed_password="not-a-real-hash",
            first_name="QA",
            last_name="Admin",
            role_id=admin_role.id,
            role=admin_role,
            is_active=True,
            is_deleted=False,
        )

        def employee(email, level):
            return User(
                email=email,
                hashed_password="not-a-real-hash",
                first_name="QA",
                last_name=email.split("@")[0],
                role_id=employee_role.id,
                position=position,
                is_active=True,
                is_deleted=False,
                user_departments=[
                    UserDepartment(
                        department_id=department.id,
                        user_level=level,
                        is_deleted=False,
                    )
                ],
            )

        employees = [
            employee("emp1@example.test", "L2"),
            employee("emp2@example.test", "L2"),
        ]
        if with_noformula_employee:
            employees.append(employee("noformula@example.test", "L1"))
        db.add_all([position, admin, *employees])
        await db.flush()

        period_range = calendar_period_range(PeriodType.MONTHLY, current_month)
        period = KPIPeriod(
            label=f"Guards test {month_label}",
            start_date=period_range.start_inclusive.astimezone(UTC).replace(tzinfo=None),
            end_date=period_range.end_exclusive.astimezone(UTC).replace(tzinfo=None),
            status=KPIPeriodStatus.OPEN,
            is_deleted=False,
        )
        formula = KPIFormula(
            name="Guards formula",
            department_id=department.id,
            position_name=position.name,
            position_id=position.id,
            user_level="L2",
            categories=[
                {
                    "name": "Sales",
                    "weight": 0.6,
                    "max_score": 5.0,
                    "evaluation_type": "TARGET",
                    "direction": "HIGHER",
                },
                {
                    "name": "Attendance",
                    "weight": 0.4,
                    "max_score": 5.0,
                    "evaluation_type": "DEDUCTION",
                    "deductions": [
                        {
                            "name": "Late Arrival",
                            "measure_type": "count",
                            "rules": [
                                {"operator": ">=", "value": 2, "deduct_score": 2}
                            ],
                        }
                    ],
                },
            ],
            scope=FormulaScope.DEPARTMENT,
            is_active=True,
            status=FormulaStatus.ACTIVE,
            effective_month=month_label,
            version=1,
            is_deleted=False,
            scoring_rules=[
                KPIScoringRuleItem(
                    category_name="attendance",
                    rule_name="late arrival",
                    measure_type="count",
                    operator=">=",
                    target_value=2,
                    deduct_score=2,
                )
            ],
        )
        db.add_all([period, formula])
        for spec in targets:
            db.add(
                Target(
                    name=spec.get("name", "Sales"),
                    department_id=(
                        department.id if spec.get("scope", "department") == "department" else None
                    ),
                    target_value=spec.get("value", 100.0),
                    metric_type=spec.get("metric_type", MetricType.COUNT),
                    target_month=spec.get("month", month_label),
                    status=spec.get("status", TargetStatus.ACTIVE),
                    is_deleted=False,
                )
            )
        await db.commit()
        return engine, session_factory, admin, employees, period


async def _client(session_factory, admin):
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.limiter = limiter
    app.state.limiter.enabled = False

    async def override_db():
        async with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: admin
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _upload_bytes(rows):
    """rows: list of (email, late_arrival, sales)."""
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "KPI_Data"
    worksheet.append(HEADERS)
    for email, late_arrival, sales in rows:
        worksheet.append(
            [email, "QA Employee", "Alpha", "Executive", "L2", late_arrival, sales]
        )
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


async def _upload(client, content, period_id):
    return await client.post(
        "/api/v1/kpi-uploads/monthly-data",
        data={"period_id": str(period_id)},
        files={
            "file": (
                "KPI_Master_Template.xlsx",
                content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )


def _run(tmp_path, scenario, **setup_kwargs):
    async def main():
        engine, factory, admin, employees, period = await _setup(
            tmp_path, **setup_kwargs
        )
        storage = _FakeStorage()
        patches = (
            patch.object(upload_router_module, "storage_service", storage),
            patch.object(upload_jobs_module, "storage_service", storage),
            patch.object(upload_jobs_module, "AsyncSessionLocal", factory),
        )
        for patcher in patches:
            patcher.start()
        try:
            async with await _client(factory, admin) as client:
                await scenario(client, factory, period)
        finally:
            for patcher in patches:
                patcher.stop()
            limiter.enabled = True
            await engine.dispose()

    asyncio.run(main())



async def _upload_expect_worker_failure(client, factory, content, period_id):
    """M1 contract: enqueue queues (202), the pickup fails the job
    with validation_error + the named errors, zero records written.
    Returns the error list."""
    response = await _upload(client, content, period_id)
    assert response.status_code == 202, response.text
    job_id = response.json()["job_id"]
    processed = await run_kpi_upload_pickup()
    assert str(processed) == job_id
    status = await client.get(f"/api/v1/kpi-uploads/monthly-data/jobs/{job_id}")
    assert status.json()["status"] == "failed", status.text
    assert status.json()["error_code"] == "validation_error"
    async with factory() as db:
        records = (await db.execute(select(KPIRecord))).scalars().all()
    assert records == []
    return status.json()["error_detail"]


GOOD_ROWS = [("emp1@example.test", 1, 80), ("emp2@example.test", 0, 120)]


# --- Item 1: TARGET target check -------------------------------------------


def test_upload_blocked_when_target_row_missing(tmp_path):
    async def scenario(client, factory, period):
        errors = await _upload_expect_worker_failure(
            client, factory, _upload_bytes(GOOD_ROWS), period.id
        )
        assert any(
            "'Sales'" in error and "no active target row" in error
            for error in errors
        ), errors
        async with factory() as db:
            jobs = (await db.execute(select(KpiUploadJob))).scalars().all()
        assert len(jobs) == 1 and jobs[0].status == "FAILED"

    _run(tmp_path, scenario, targets=[])


def test_upload_blocked_when_duplicate_department_targets(tmp_path):
    async def scenario(client, factory, period):
        errors = await _upload_expect_worker_failure(
            client, factory, _upload_bytes(GOOD_ROWS), period.id
        )
        assert any(
            "'Sales'" in error and "2 active department target rows" in error
            for error in errors
        ), errors

    _run(tmp_path, scenario, targets=[{"value": 100}, {"value": 200}])


def test_upload_blocked_when_duplicate_global_targets(tmp_path):
    async def scenario(client, factory, period):
        errors = await _upload_expect_worker_failure(
            client, factory, _upload_bytes(GOOD_ROWS), period.id
        )
        assert any(
            "'Sales'" in error and "2 active company-wide target rows" in error
            for error in errors
        ), errors

    _run(
        tmp_path,
        scenario,
        targets=[
            {"scope": "global", "value": 100},
            {"scope": "global", "value": 200},
        ],
    )


def test_department_plus_global_target_is_not_duplicate(tmp_path):
    async def scenario(client, factory, period):
        response = await _upload(client, _upload_bytes(GOOD_ROWS), period.id)
        assert response.status_code == 202, response.text

    _run(
        tmp_path,
        scenario,
        targets=[{"value": 100}, {"scope": "global", "value": 200}],
    )


def test_global_target_alone_satisfies(tmp_path):
    async def scenario(client, factory, period):
        response = await _upload(client, _upload_bytes(GOOD_ROWS), period.id)
        assert response.status_code == 202, response.text

    _run(tmp_path, scenario, targets=[{"scope": "global", "value": 100}])


def test_upload_blocked_when_target_value_not_positive(tmp_path):
    async def scenario(client, factory, period):
        errors = await _upload_expect_worker_failure(
            client, factory, _upload_bytes(GOOD_ROWS), period.id
        )
        assert any(
            "'Sales'" in error and "0 or less" in error for error in errors
        ), errors

    _run(tmp_path, scenario, targets=[{"value": 0}])


def test_upload_blocked_when_target_not_active(tmp_path):
    async def scenario(client, factory, period):
        errors = await _upload_expect_worker_failure(
            client, factory, _upload_bytes(GOOD_ROWS), period.id
        )
        assert any("no active target row" in error for error in errors), errors

    _run(
        tmp_path,
        scenario,
        targets=[{"value": 100, "status": TargetStatus.ACHIEVED}],
    )


# --- Item 2: negative range validation --------------------------------------


def test_negative_count_actual_rejected(tmp_path):
    async def scenario(client, factory, period):
        rows = [("emp1@example.test", 1, -5), ("emp2@example.test", 0, 120)]
        errors = await _upload_expect_worker_failure(
            client, factory, _upload_bytes(rows), period.id
        )
        assert any(
            "Row 2" in error
            and "emp1@example.test" in error
            and "Sales" in error
            and "must not be negative" in error
            for error in errors
        ), errors

    _run(tmp_path, scenario, targets=[{"value": 100}])


def test_negative_percentage_actual_rejected(tmp_path):
    async def scenario(client, factory, period):
        rows = [("emp1@example.test", 1, -1), ("emp2@example.test", 0, 50)]
        errors = await _upload_expect_worker_failure(
            client, factory, _upload_bytes(rows), period.id
        )
        assert any("must not be negative" in error for error in errors), errors

    _run(
        tmp_path,
        scenario,
        targets=[{"value": 90, "metric_type": MetricType.PERCENTAGE}],
    )


def test_negative_currency_actual_allowed(tmp_path):
    async def scenario(client, factory, period):
        rows = [("emp1@example.test", 1, -500), ("emp2@example.test", 0, 120)]
        response = await _upload(client, _upload_bytes(rows), period.id)
        assert response.status_code == 202, response.text

    _run(
        tmp_path,
        scenario,
        targets=[{"value": 1000, "metric_type": MetricType.CURRENCY}],
    )


def test_negative_deduction_count_rejected(tmp_path):
    async def scenario(client, factory, period):
        rows = [("emp1@example.test", -1, 80), ("emp2@example.test", 0, 120)]
        errors = await _upload_expect_worker_failure(
            client, factory, _upload_bytes(rows), period.id
        )
        assert any(
            "Late Arrival" in error and "must not be negative" in error
            for error in errors
        ), errors

    _run(tmp_path, scenario, targets=[{"value": 100}])


def test_over_achievement_not_capped(tmp_path):
    async def scenario(client, factory, period):
        rows = [("emp1@example.test", 1, 999999), ("emp2@example.test", 0, 120)]
        response = await _upload(client, _upload_bytes(rows), period.id)
        assert response.status_code == 202, response.text

    _run(tmp_path, scenario, targets=[{"value": 100}])


# --- Item 3: skipped-employee reporting on template export ------------------


def test_template_reports_skipped_employee(tmp_path):
    async def scenario(client, factory, period):
        response = await client.get(
            "/api/v1/kpi-uploads/export-template",
            params={"period_id": str(period.id)},
        )
        assert response.status_code == 200, response.text
        assert response.headers["x-skipped-employees-count"] == "1"
        workbook = load_workbook(io.BytesIO(response.content))
        assert workbook.sheetnames == ["KPI_Data", "Warnings", "How to fill"]
        # Date is column 1 now; Email located by header name.
        _headers = [c.value for c in workbook["KPI_Data"][1]]
        _email_idx = _headers.index("Email")
        data_emails = [
            row[_email_idx].value for row in workbook["KPI_Data"].iter_rows(min_row=2)
        ]
        assert sorted(data_emails) == ["emp1@example.test", "emp2@example.test"]
        warnings = workbook["Warnings"]
        warning_rows = [
            [cell.value for cell in row] for row in warnings.iter_rows(min_row=3)
        ]
        assert len(warning_rows) == 1
        assert "noformula@example.test" in warning_rows[0]
        assert "No applicable KPI formula" in warning_rows[0][-1]

        # Round-trip: filling the template (Warnings sheet present)
        # still uploads cleanly.
        worksheet = workbook["KPI_Data"]
        headers = [cell.value for cell in worksheet[1]]
        late_col = headers.index("Late Arrival") + 1
        sales_col = headers.index("Sales") + 1
        for row_index in (2, 3):
            worksheet.cell(row_index, late_col, 1)
            worksheet.cell(row_index, sales_col, 80)
        output = io.BytesIO()
        workbook.save(output)
        workbook.close()
        upload = await _upload(client, output.getvalue(), period.id)
        assert upload.status_code == 202, upload.text

    _run(tmp_path, scenario, targets=[{"value": 100}])


def test_template_no_skipped_no_warnings_sheet(tmp_path):
    async def scenario(client, factory, period):
        response = await client.get(
            "/api/v1/kpi-uploads/export-template",
            params={"period_id": str(period.id)},
        )
        assert response.status_code == 200, response.text
        assert response.headers["x-skipped-employees-count"] == "0"
        workbook = load_workbook(io.BytesIO(response.content))
        assert workbook.sheetnames == ["KPI_Data", "How to fill"]
        workbook.close()

    _run(
        tmp_path,
        scenario,
        targets=[{"value": 100}],
        with_noformula_employee=False,
    )
