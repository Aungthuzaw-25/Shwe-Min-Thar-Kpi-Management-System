from __future__ import annotations

import logging
import operator
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy import and_, desc, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.timezone import as_application_time
from app.models.user_employment_history import UserEmploymentHistory
from app.modules.kpi.engine_helpers import (
    load_month_targets,
    missing_target_actuals,
    score_formula_categories,
    score_formula_categories_detailed,
    standardize_key,
    target_category_exceedances,
)
from app.modules.kpi.overachievement import notify_overachievements
from app.modules.kpi.models import (
    FormulaStatus,
    KPIAssignment,
    KPIFormula,
    KPIFormulaPeriod,
    KPIHistory,
    KPILevelSetting,
    KPIPeriod,
    KPIPeriodStatus,
    KPIRecord,
    KPIScoringRuleItem,
    KPIStatus,
    PeriodType,
)
from app.modules.kpi.period_ranges import calendar_period_range, normalize_calendar_range
from app.modules.tasks.models.task import Task
from app.modules.tasks.models.task_review import TaskReview
from app.modules.users.models import User

# Configure Module Logger for Observability
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class KPICalculationContext:
    record_id: UUID
    assignment_id: UUID | None = None
    period_id: UUID | None = None
    formula_id: UUID | None = None
    user_id: UUID | None = None


@dataclass(frozen=True)
class ResolvedKPICalculationContext:
    user: User
    record: KPIRecord
    period: KPIPeriod
    formula: KPIFormula
    period_start: datetime
    period_end: datetime


# Python Operators Mapping for dynamic mathematical parsing
OPERATORS = {
    ">=": operator.ge, "<=": operator.le, 
    "==": operator.eq, ">": operator.gt, "<": operator.lt
}

# 🌟 ENTERPRISE FIX: Extract hardcoded localization strings to maintainable constants
LATE_SUBMISSION_KEYWORDS = ["late", "အချိန်", "နောက်ကျ"]
DEFAULT_LATE_CAT_NAME = "အချိန်မီတင်ပြခြင်း"
KPI_RECORD_NOT_FOUND = "KPI record was not found."


def _parse_numeric(value, context: str) -> float | None:
    try:
        return float(value)
    except (ValueError, TypeError):
        logger.warning("Invalid numeric value for %s", context)
        return None


def _group_scoring_rules(rules):
    grouped = {}
    for rule in rules:
        key = standardize_key(rule.rule_name)
        grouped.setdefault(key, []).append(rule)
    return grouped


def _rule_deduction(actual_value: float, rule) -> float:
    operation = OPERATORS.get(rule.operator)
    if not operation:
        logger.error("Unsupported operator '%s' in rule '%s'", rule.operator, rule.rule_name)
        return 0.0
    target = _parse_numeric(rule.target_value, f"rule {rule.rule_name}")
    deduction = _parse_numeric(rule.deduct_score, f"deduction {rule.rule_name}")
    if target is None or deduction is None or not operation(actual_value, target):
        return 0.0
    return deduction


def _score_rule_group(actual_value: float, rules) -> float:
    return max((_rule_deduction(actual_value, rule) for rule in rules), default=0.0)


def _merge_kpi_data(deduction_values, deduction_counts, manual_data):
    merged = {}
    for key, values in deduction_values.items():
        value = min(values) if all(item <= 100 for item in values) else sum(values)
        normalized = standardize_key(key)
        merged[normalized] = merged.get(normalized, 0.0) + value
    for key, value in deduction_counts.items():
        normalized = standardize_key(key)
        merged[normalized] = merged.get(normalized, 0.0) + float(value)
    for key, value in manual_data.items():
        try:
            normalized = standardize_key(key)
            merged[normalized] = merged.get(normalized, 0.0) + float(value)
        except (ValueError, TypeError):
            logger.warning("Skipping non-numeric manual data for key %s", key)
    return merged


def _normalize_user_level(value):
    normalized = str(value or "").strip().upper().replace("LEVEL ", "L")
    return normalized if normalized in {"L0", "L1", "L2"} else None


# ----------------------------------------------------------------------
# Employment as of a date — KPI timing rule (Zenn, 2026-12-15)
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class EmploymentSnapshot:
    """Department / position / level used for formula targeting."""

    department_id: UUID | None
    department_name: str | None
    position_id: UUID | None
    position_name: str | None
    user_level: str | None


def _live_employment(user) -> EmploymentSnapshot:
    department_id, user_level = _active_membership_context(user)
    if not department_id and _has_active_position(user):
        department_id = user.position.department_id
    return EmploymentSnapshot(
        department_id=department_id,
        department_name=None,
        position_id=user.position_id,
        position_name=user.position.name if user.position else None,
        user_level=user_level,
    )


def _row_effective_date(row: UserEmploymentHistory) -> date:
    if row.effective_from is not None:
        return row.effective_from
    if row.created_at is None:
        # Legacy/seed rows can lack created_at; treat as earliest.
        return date.min
    return as_application_time(row.created_at).date()


def _row_sort_key(row):
    return (
        _row_effective_date(row),
        row.created_at or datetime.min,
        str(row.id),
    )



def _fill_missing_from_live(snapshot: EmploymentSnapshot, user) -> EmploymentSnapshot:
    """Partial history rows (NULL dept/level/position) must not make
    an employee unmatchable: missing fields fall back to live
    employment. Present snapshot fields always win (timing rule)."""
    if all(
        value is not None
        for value in (
            snapshot.department_id,
            snapshot.position_id,
            snapshot.position_name,
            snapshot.user_level,
        )
    ):
        return snapshot
    live = _live_employment(user)
    return EmploymentSnapshot(
        department_id=snapshot.department_id or live.department_id,
        department_name=snapshot.department_name or live.department_name,
        position_id=snapshot.position_id or live.position_id,
        position_name=snapshot.position_name or live.position_name,
        user_level=snapshot.user_level or live.user_level,
    )

def _pick_employment_as_of(rows, user, as_of: date) -> EmploymentSnapshot:
    """Boundary rules from the Database design doc: a change applies
    to a period iff its effective date is on or before the period
    start date (Yangon). Latest eligible row's new_* is the state;
    no eligible row falls back to joined-mid-period live employment,
    else the earliest row's old_* (or the launch seed's new_*)."""
    if not rows:
        return _live_employment(user)
    eligible = [row for row in rows if _row_effective_date(row) <= as_of]
    if eligible:
        row = max(eligible, key=_row_sort_key)
        return _fill_missing_from_live(
            EmploymentSnapshot(
                department_id=row.new_department_id,
                department_name=row.new_department_name,
                position_id=row.new_position_id,
                position_name=row.new_position_name,
                user_level=_normalize_user_level(row.new_user_level),
            ),
            user,
        )
    if user.created_at and as_application_time(user.created_at).date() > as_of:
        # Joined after the period started: first period uses live
        # employment.
        return _live_employment(user)
    earliest = min(rows, key=_row_sort_key)
    if (
        earliest.old_department_id is not None
        or earliest.old_department_name is not None
        or earliest.old_position_id is not None
        or earliest.old_position_name is not None
        or earliest.old_user_level is not None
    ):
        return _fill_missing_from_live(
            EmploymentSnapshot(
                department_id=earliest.old_department_id,
                department_name=earliest.old_department_name,
                position_id=earliest.old_position_id,
                position_name=earliest.old_position_name,
                user_level=_normalize_user_level(earliest.old_user_level),
            ),
            user,
        )
    # Launch seed: employment at launch is the best proxy for
    # pre-launch periods.
    return _fill_missing_from_live(
        EmploymentSnapshot(
            department_id=earliest.new_department_id,
            department_name=earliest.new_department_name,
            position_id=earliest.new_position_id,
            position_name=earliest.new_position_name,
            user_level=_normalize_user_level(earliest.new_user_level),
        ),
        user,
    )


async def employment_as_of(db, user, as_of: date) -> EmploymentSnapshot:
    """Employment state for KPI resolution as of a Yangon date
    (normally a period's start date)."""
    if getattr(user, "id", None) is None:
        return _live_employment(user)
    rows = (
        await db.execute(
            select(UserEmploymentHistory).where(
                UserEmploymentHistory.user_id == user.id
            )
        )
    ).scalars().all()
    return _pick_employment_as_of(rows, user, as_of)


async def employment_as_of_bulk(db, users, as_of: date) -> dict:
    """Bulk variant for upload/template scope: ONE history query for
    all scoped users, picked per user in Python (statement count)."""
    users = list(users)
    if not users:
        return {}
    identified = [user for user in users if getattr(user, "id", None) is not None]
    rows = (
        await db.execute(
            select(UserEmploymentHistory).where(
                UserEmploymentHistory.user_id.in_([user.id for user in identified])
            )
        )
    ).scalars().all() if identified else []
    rows_by_user: dict = {}
    for row in rows:
        rows_by_user.setdefault(row.user_id, []).append(row)
    return {
        user.id: _pick_employment_as_of(rows_by_user.get(user.id, []), user, as_of)
        for user in users
    }


def _employment_position_filter(employment: EmploymentSnapshot):
    if employment.position_id:
        if employment.position_name:
            return or_(
                KPIFormula.position_id == employment.position_id,
                and_(
                    KPIFormula.position_id.is_(None),
                    KPIFormula.position_name == employment.position_name,
                ),
            )
        return KPIFormula.position_id == employment.position_id
    # Position deleted since (FK SET NULL) or never held: the name
    # snapshot still matches name-targeted formulas; no name at all
    # keeps the historical "Unknown" targeting.
    return and_(
        KPIFormula.position_id.is_(None),
        KPIFormula.position_name == (employment.position_name or "Unknown"),
    )



def _formula_matches_employment(candidate, employment, user, user_level) -> bool:
    """Tolerant targeting match: level normalized (Level 2 == L2),
    position by id or case-insensitive name (CASHIER == Cashier),
    region-less formula applies everywhere."""
    if _normalize_user_level(candidate.user_level) != user_level:
        return False
    if candidate.region_town and user.region_town:
        if candidate.region_town.strip().casefold() != user.region_town.strip().casefold():
            return False
    if employment.position_id and candidate.position_id:
        return candidate.position_id == employment.position_id
    candidate_name = (candidate.position_name or "").strip().casefold()
    employment_name = (employment.position_name or "").strip().casefold()
    if candidate_name and employment_name:
        return candidate_name == employment_name
    return not candidate_name and not candidate.position_id

async def _find_fallback_formula(db, user, target_month: str, employment=None):
    if employment is None:
        year, month = (int(part) for part in target_month.split("-"))
        employment = await employment_as_of(db, user, date(year, month, 1))
    department_id, user_level = employment.department_id, employment.user_level
    if not department_id and _has_active_position(user):
        department_id = user.position.department_id
    if not department_id or not user_level:
        return None
    statement = select(KPIFormula).options(
        selectinload(KPIFormula.scoring_rules)
    ).where(
        KPIFormula.department_id == department_id,
        KPIFormula.status == FormulaStatus.ACTIVE,
        KPIFormula.is_active == True,
        KPIFormula.is_deleted == False,
        or_(
            KPIFormula.effective_month.is_(None),
            KPIFormula.effective_month <= target_month,
        ),
    )
    statement = statement.order_by(
        desc(KPIFormula.effective_month), desc(KPIFormula.version), KPIFormula.id
    )
    formulas = [
        candidate
        for candidate in (await db.execute(statement)).scalars().all()
        if _formula_matches_employment(candidate, employment, user, user_level)
    ]
    _validate_fallback_formula_priority(formulas)
    return formulas[0] if formulas else None


def _active_membership_context(user) -> tuple[UUID | None, str | None]:
    memberships = [
        membership
        for membership in (user.user_departments or [])
        if not getattr(membership, "is_deleted", False)
    ]
    if not memberships:
        return None, None
    membership = memberships[0]
    return membership.department_id, _normalize_user_level(membership.user_level)


def _has_active_position(user) -> bool:
    return bool(
        user.position
        and user.position.is_active
        and not user.position.is_deleted
    )


def _validate_fallback_formula_priority(formulas) -> None:
    if (
        len(formulas) > 1
        and formulas[0].effective_month == formulas[1].effective_month
        and formulas[0].version == formulas[1].version
    ):
        raise ValueError("Multiple equally-prioritized active KPI formulas matched the user.")


# ----------------------------------------------------------------------
# Formula <-> period applicability — THE single rule (Zenn, 2026-10-24)
# ----------------------------------------------------------------------
async def formula_period_links(db: AsyncSession, formula_id) -> list:
    """All link rows (current + history) for one formula."""
    return (
        await db.execute(
            select(KPIFormulaPeriod).where(
                KPIFormulaPeriod.formula_id == formula_id
            )
        )
    ).scalars().all()


async def formula_applies_to_period(
    db: AsyncSession, formula: KPIFormula, period: KPIPeriod
) -> bool:
    """The one applicability rule, used by downloads AND calculation:

    1. ``closed_at`` set -> applies nowhere.
    2. Has CURRENT links -> applies exactly to those periods.
    3. Never had any link row -> legacy ``effective_month`` rule
       (NULL = always; otherwise effective from that month onward).
    4. Has link history but nothing current -> applies nowhere
       (an explicitly-linked formula never falls back to legacy).
    """
    if formula.closed_at is not None:
        return False
    links = await formula_period_links(db, formula.id)
    current = [link for link in links if link.is_current]
    if current:
        return any(link.period_id == period.id for link in current)
    if links:
        return False
    if formula.effective_month is None:
        return True
    period_month = as_application_time(period.start_date).strftime("%Y-%m")
    return formula.effective_month <= period_month


async def _find_fallback_formula_for_period(db, user, period, employment=None):
    """Fallback targeting (department/level/position) for ONE period,
    filtered by the single applicability rule. Formulas with a
    current link to this period outrank legacy-applicable ones;
    within a tier the historical priority holds (effective_month,
    then version).

    Targeting reads employment AS OF the period start (KPI timing
    rule): a mid-period promotion/transfer keeps the old formula
    until the next period. Callers resolving many users pass a
    bulk-preloaded snapshot to keep the statement count flat."""
    if employment is None:
        employment = await employment_as_of(
            db, user, as_application_time(period.start_date).date()
        )
    department_id, user_level = employment.department_id, employment.user_level
    if not department_id and _has_active_position(user):
        department_id = user.position.department_id
    if not department_id or not user_level:
        return None
    statement = select(KPIFormula).options(
        selectinload(KPIFormula.scoring_rules)
    ).where(
        KPIFormula.department_id == department_id,
        KPIFormula.status == FormulaStatus.ACTIVE,
        KPIFormula.is_active == True,
        KPIFormula.is_deleted == False,
    )
    candidates = [
        candidate
        for candidate in (await db.execute(statement)).scalars().all()
        if _formula_matches_employment(candidate, employment, user, user_level)
    ]
    applicable = []
    for candidate in candidates:
        if await formula_applies_to_period(db, candidate, period):
            links = await formula_period_links(db, candidate.id)
            linked_here = any(
                link.is_current and link.period_id == period.id for link in links
            )
            applicable.append((0 if linked_here else 1, candidate))
    if not applicable:
        return None
    applicable.sort(key=lambda item: item[0])
    tier = [c for tier_no, c in applicable if tier_no == applicable[0][0]]
    # Priority: effective_month desc, version desc, id asc as the
    # deterministic tail (mirrors the legacy query's ordering).
    tier.sort(key=lambda f: str(f.id))
    tier.sort(
        key=lambda f: (f.effective_month or "", f.version),
        reverse=True,
    )
    _validate_fallback_formula_priority(tier)
    return tier[0]


async def any_formula_applies_to_period(
    db: AsyncSession, period: KPIPeriod, department_ids=None
) -> bool:
    """True when at least one live formula applies to the period
    (used to explain a template download failure precisely)."""
    statement = select(KPIFormula).where(
        KPIFormula.status == FormulaStatus.ACTIVE,
        KPIFormula.is_active == True,
        KPIFormula.is_deleted == False,
        KPIFormula.closed_at.is_(None),
    )
    if department_ids is not None:
        statement = statement.where(
            KPIFormula.department_id.in_(department_ids)
        )
    for candidate in (await db.execute(statement)).scalars().all():
        if await formula_applies_to_period(db, candidate, period):
            return True
    return False


async def _collect_deductions(db, user, formula, period_start, period_end):
    start = as_application_time(period_start)
    end = as_application_time(period_end)
    created_start = start.astimezone(UTC).replace(tzinfo=None)
    created_end = end.astimezone(UTC).replace(tzinfo=None)
    date_filter = or_(
        and_(Task.due_date >= start, Task.due_date < end),
        and_(
            Task.due_date.is_(None),
            Task.created_at >= created_start,
            Task.created_at < created_end,
        ),
    )
    # Stage 2: structured deduction FK preferred; comment parse is
    # the legacy fallback for rows without deduction_rule_id.
    l2 = select(TaskReview.task_id, TaskReview.comments, KPIScoringRuleItem.rule_name).join(Task, TaskReview.task_id == Task.id).outerjoin(KPIScoringRuleItem, TaskReview.deduction_rule_id == KPIScoringRuleItem.id).where(
        Task.owner_id == user.id,
        Task.is_deleted == False,
        TaskReview.is_deleted == False,
        TaskReview.action.in_(["REJECTED", "REJECTED_OVERRIDE"]),
        TaskReview.reviewer_level.in_(["L1", "Level 1"]),
        date_filter,
    )
    l1 = select(TaskReview.task_id, TaskReview.comments, KPIScoringRuleItem.rule_name).join(Task, TaskReview.task_id == Task.id).outerjoin(KPIScoringRuleItem, TaskReview.deduction_rule_id == KPIScoringRuleItem.id).where(
        TaskReview.task_id.in_(select(TaskReview.task_id).where(
            TaskReview.reviewer_id == user.id,
            TaskReview.action == "APPROVED",
            TaskReview.reviewer_level.in_(["L1", "Level 1"]),
        ).scalar_subquery()),
        TaskReview.reviewer_level.in_(["L0", "Level 0"]),
        TaskReview.action.in_(["REJECTED", "REJECTED_OVERRIDE"]),
        Task.is_deleted == False,
        TaskReview.is_deleted == False,
        date_filter,
    )
    comments = await _rejection_comments(db, l2, l1)
    counts, values, rejected_task_ids = _parse_rejection_comments(comments)
    late_count = await _late_task_count(
        db, user, date_filter, rejected_task_ids, period_end
    )
    if late_count:
        late_name = _late_category_name(formula)
        counts[late_name] = counts.get(late_name, 0) + late_count
    return counts, values


async def _rejection_comments(db, level_two_statement, level_one_statement):
    level_two_comments = (await db.execute(level_two_statement)).all()
    level_one_comments = (await db.execute(level_one_statement)).all()
    return level_two_comments + level_one_comments


def _parse_rejection_comments(comments):
    counts, values = {}, {}
    rejected_task_ids = set()
    for row in comments:
        task_id, comment = row[0], row[1]
        fk_rule_name = row[2] if len(row) > 2 else None
        rejected_task_ids.add(task_id)
        if fk_rule_name:
            rule_name = str(fk_rule_name).strip()
        elif comment:
            match = re.search(r"\[KPI Deduction:([^\]]+)\]", comment)
            if not match:
                continue
            rule_name = match.group(1).strip()
        else:
            continue
        value_match = (
            re.search(r"\[Value:\s*([\d\.]+)\]", comment) if comment else None
        )
        if value_match:
            value = _parse_numeric(value_match.group(1), f"comment {rule_name}")
            if value is not None:
                values.setdefault(rule_name, []).append(value)
        else:
            counts[rule_name] = counts.get(rule_name, 0) + 1
    return counts, values, rejected_task_ids


async def _late_task_count(db, user, date_filter, rejected_task_ids, period_end=None) -> int:
    late_query = select(func.count(Task.id)).where(
        Task.owner_id == user.id, Task.is_late == True, Task.is_deleted == False,
        # Timeliness is only for supervisor-assigned tasks (design);
        # own daily tasks (assigner == owner) never count.
        Task.assigner_id != Task.owner_id,
        date_filter,
        _late_task_rejection_filter(rejected_task_ids),
    )
    submitted_late = (await db.execute(late_query)).scalar() or 0
    return submitted_late + await _never_submitted_late_count(
        db, user, date_filter, period_end
    )


async def _never_submitted_late_count(db, user, date_filter, period_end) -> int:
    """Gap G2: a task past due_date + grace that was never submitted
    (still DRAFT) counts as late at calculation. is_late is only set
    on submit, so without this an employee who never submits escapes
    the timeliness deduction entirely."""
    if period_end is None:
        return 0
    from app.modules.tasks.models.task import TaskStatus

    rows = (
        await db.execute(
            select(Task.due_date, Task.grace_period_days).where(
                Task.owner_id == user.id,
                Task.status == TaskStatus.DRAFT,
                Task.is_deleted == False,
                Task.due_date.isnot(None),
                # Assigned tasks only — own daily tasks never count
                # into timeliness (design).
                Task.assigner_id != Task.owner_id,
                date_filter,
            )
        )
    ).all()
    now = datetime.now(UTC)
    cutoff = min(now, as_application_time(period_end).astimezone(UTC))
    count = 0
    for due_date, grace_days in rows:
        due = due_date if due_date.tzinfo else due_date.replace(tzinfo=UTC)
        if (cutoff - due).days > (grace_days or 0):
            count += 1
    return count


def _late_task_rejection_filter(rejected_task_ids):
    if rejected_task_ids:
        return ~Task.id.in_(rejected_task_ids)
    return True


def _strip_manual_timeliness(formula, manual_data: dict) -> dict:
    """Gap G3: the timeliness count is auto-calculated from tasks.
    A manual workbook value for the timeliness category or its rules
    is IGNORED (not added), so an admin entering the late count in
    the template cannot double it."""
    if not manual_data:
        return manual_data
    late_keys = {standardize_key(_late_category_name(formula))}
    for category in formula.categories or []:
        if standardize_key(category.get("name", "")) in late_keys:
            for deduction in category.get("deductions") or []:
                if isinstance(deduction, dict) and deduction.get("name"):
                    late_keys.add(standardize_key(deduction["name"]))
    return {
        key: value
        for key, value in manual_data.items()
        if standardize_key(key) not in late_keys
    }


def _late_category_name(formula) -> str:
    return next(
        (
            category.get("name", "")
            for category in formula.categories
            if any(
                keyword in category.get("name", "").lower()
                for keyword in LATE_SUBMISSION_KEYWORDS
            )
        ),
        DEFAULT_LATE_CAT_NAME,
    )


def _validate_context_record_ids(
    context: KPICalculationContext, record: KPIRecord
) -> None:
    if context.user_id is not None and context.user_id != record.user_id:
        raise ValueError("KPI record does not belong to the requested user.")
    if context.period_id is not None and context.period_id != record.kpi_period_id:
        raise ValueError("KPI record does not belong to the requested period.")
    if context.formula_id is not None and context.formula_id != record.formula_id:
        raise ValueError("KPI record does not use the requested formula.")


def _validate_explicit_record_entities(
    record: KPIRecord,
    user: User | None,
    period: KPIPeriod | None,
    formula: KPIFormula | None,
) -> None:
    if user is None or user.is_deleted or not user.is_active:
        raise ValueError("KPI record user is unavailable.")
    if period is None or period.is_deleted:
        raise ValueError("KPI record must reference an available KPI period.")
    if period.status in {
        KPIPeriodStatus.FINALIZED,
        KPIPeriodStatus.LOCKED,
        KPIPeriodStatus.CANCELLED,
    }:
        raise ValueError("KPI calculation is not allowed for a finalized, locked, or cancelled period.")
    if (
        formula is None
        or formula.is_deleted
        or not formula.is_active
        or formula.status != FormulaStatus.ACTIVE
    ):
        raise ValueError("KPI record formula is unavailable.")
    if record.is_frozen or record.is_overridden:
        raise ValueError("Frozen or overridden KPI records cannot be recalculated.")


def _validated_record_period_range(
    record: KPIRecord, period: KPIPeriod
):
    period_range = normalize_calendar_range(period.start_date, period.end_date)
    if period_range.start_inclusive is None or period_range.end_exclusive is None:
        raise ValueError("KPI period boundaries are incomplete.")
    boundaries_match = (
        as_application_time(period.start_date) == period_range.start_inclusive
        and as_application_time(period.end_date) == period_range.end_exclusive
        and as_application_time(record.period_start) == period_range.start_inclusive
        and as_application_time(record.period_end) == period_range.end_exclusive
    )
    if not boundaries_match:
        raise ValueError("KPI record and period must use matching calendar boundaries.")
    return period_range


async def _validate_record_assignment(
    db: AsyncSession,
    context: KPICalculationContext,
    record: KPIRecord,
) -> None:
    if context.assignment_id is None:
        return
    assignment = await db.get(KPIAssignment, context.assignment_id)
    if assignment is None or assignment.is_deleted:
        raise ValueError("KPI assignment is unavailable.")
    assignment_matches_record = (
        assignment.user_id == record.user_id
        and assignment.kpi_period_id == record.kpi_period_id
        and assignment.kpi_formula_id == record.formula_id
    )
    if not assignment_matches_record:
        raise ValueError("KPI assignment does not match the selected record.")


def _validate_formula_effective_month(
    formula: KPIFormula, effective_month: str
) -> None:
    # Retained for compatibility with older callers/tests; the live
    # rule is formula_applies_to_period (links/closed/legacy).
    if formula.effective_month and formula.effective_month > effective_month:
        raise ValueError("KPI record formula is not effective for the selected period.")


async def _apply_record_snapshots(
    db, record, user, formula, department_name: str | None = None
) -> None:
    """Stamp the identity snapshots at calculation time (retention
    design): the person's name and the department name live ON the
    record, so a past score stays attributable after the account is
    archived or removed.

    department_name: pre-loaded name for formula.department_id
    (the upload loop loads it once per department); when None it
    is queried here, as before.
    """
    name = f"{user.first_name or ''} {user.last_name or ''}".strip()
    if name:
        record.employee_name = name
    if formula.department_id is not None:
        if department_name is None:
            from app.modules.departments.models import Department

            department_name = (
                await db.execute(
                    select(Department.name).where(Department.id == formula.department_id)
                )
            ).scalar_one_or_none()
        if department_name:
            record.department_name = department_name
    if getattr(user, "resigned_at", None) is not None:
        record.employee_resigned_at = user.resigned_at


async def _save_kpi_record(
    db,
    user,
    formula,
    period,
    period_type,
    period_start,
    period_end,
    total_score,
    percentage,
    explicit_record_id: UUID | None = None,
    department_name: str | None = None,
    period_locked: bool = False,
):
    if not period_locked:
        await _ensure_period_open(db, period)
    statement = _kpi_record_statement(
        user, period_type, period_start, explicit_record_id
    )
    record = (await db.execute(statement)).scalars().first()
    if explicit_record_id is not None:
        _validate_saved_record_context(record, user, formula, period)
    if record:
        if record.is_frozen or record.is_overridden:
            if explicit_record_id is not None:
                raise ValueError("Frozen or overridden KPI records cannot be recalculated.")
            # No recalculation happened: no new exceedances, no notice.
            return None
        _update_kpi_record(
            db, record, formula, period, period_end, total_score, percentage,
            explicit_record_id,
        )
        await _apply_record_snapshots(db, record, user, formula, department_name)
        return record
    if explicit_record_id is not None:
        raise ValueError(KPI_RECORD_NOT_FOUND)
    record = KPIRecord(
        user_id=user.id,
        department_id=formula.department_id,
        formula_id=formula.id,
        period_type=period_type,
        period_start=period_start,
        period_end=period_end,
        kpi_period_id=period.id if period else None,
        weighted_score=total_score,
        raw_score=total_score,
        percentage=percentage,
        status_bucket=KPICalculationEngine.get_grade(percentage),
    )
    await _apply_record_snapshots(db, record, user, formula, department_name)
    db.add(record)
    return record


async def _ensure_period_open(db, period) -> None:
    if period is not None:
        # Select the STATUS column, not the entity: a SELECT of the
        # entity returns the session's identity-mapped instance
        # WITHOUT refreshing it (expire_on_commit=False), so a
        # period finalized by another session mid-loop would still
        # read OPEN here and later users would write into a
        # finalized period. The scalar re-query reads the row's
        # current committed value on every call (1 stmt per user).
        status = (await db.execute(
            select(KPIPeriod.status)
            .where(KPIPeriod.id == period.id)
            .with_for_update()
        )).scalars().first()
        if status in {
            KPIPeriodStatus.FINALIZED, KPIPeriodStatus.LOCKED, KPIPeriodStatus.CANCELLED
        }:
            raise ValueError("KPI calculation is not allowed for a finalized, locked, or cancelled period.")


def _kpi_record_statement(user, period_type, period_start, explicit_record_id):
    if explicit_record_id is not None:
        return select(KPIRecord).where(
            KPIRecord.id == explicit_record_id,
            KPIRecord.is_deleted.is_(False),
        ).with_for_update()
    return select(KPIRecord).where(
        KPIRecord.user_id == user.id,
        KPIRecord.period_type == period_type,
        KPIRecord.period_start == period_start,
        KPIRecord.is_deleted == False,
    ).with_for_update()


def _validate_saved_record_context(record, user, formula, period) -> None:
    if record is None:
        raise ValueError(KPI_RECORD_NOT_FOUND)
    matches_context = (
        record.user_id == user.id
        and record.formula_id == formula.id
        and record.kpi_period_id == period.id
    )
    if not matches_context:
        raise ValueError("KPI record context changed during calculation.")


def _recalculation_provenance_changes(record, formula, period, period_end):
    changes = []
    values = (
        ("department_id", record.department_id, formula.department_id),
        ("formula_id", record.formula_id, formula.id),
        ("kpi_period_id", record.kpi_period_id, period.id if period else None),
        ("period_end", record.period_end, period_end),
    )
    for field_name, old_value, new_value in values:
        values_differ = old_value != new_value
        if field_name == "period_end" and old_value is not None and new_value is not None:
            values_differ = (
                as_application_time(old_value) != as_application_time(new_value)
            )
        if values_differ:
            changes.append(f"{field_name}: {old_value} -> {new_value}")
    return changes


def _record_recalculation_history(
    db, record, old_score, old_percentage, old_status, provenance_changes
) -> None:
    if not (
        old_score != float(record.weighted_score)
        or old_percentage != float(record.percentage)
        or old_status != record.status_bucket
        or provenance_changes
    ):
        return
    reason = (
        "Automatic KPI recalculation"
        if not provenance_changes
        else "Automatic KPI recalculation; " + "; ".join(provenance_changes)
    )
    db.add(
        KPIHistory(
            kpi_record_id=record.id,
            old_percentage=old_percentage,
            new_percentage=float(record.percentage),
            old_weighted_score=old_score,
            new_weighted_score=float(record.weighted_score),
            old_status=old_status,
            new_status=record.status_bucket,
            reason=reason,
        )
    )


def _update_kpi_record(
    db, record, formula, period, period_end, total_score, percentage,
    explicit_record_id,
) -> None:
    old_score = float(record.weighted_score or 0.0)
    old_percentage = float(record.percentage or 0.0)
    old_status = record.status_bucket
    provenance_changes = _recalculation_provenance_changes(
        record, formula, period, period_end
    )
    record.weighted_score = total_score
    record.raw_score = total_score
    record.percentage = percentage
    record.status_bucket = KPICalculationEngine.get_grade(percentage)
    record.department_id = formula.department_id
    record.formula_id = formula.id
    record.period_end = period_end
    if explicit_record_id is None:
        record.kpi_period_id = period.id if period else None
    _record_recalculation_history(
        db, record, old_score, old_percentage, old_status, provenance_changes
    )


def formula_max_score(formula) -> float:
    return sum(
        float(category.get("max_score", 5.0))
        * (
            float(category.get("weight", 0.0))
            if float(category.get("weight", 0.0)) <= 1
            else float(category.get("weight", 0.0)) / 100
        )
        for category in (formula.categories or [])
    )


async def recompute_category_breakdown(
    db, user, formula, period_start, period_end
) -> list[dict]:
    """Recompute per-category scores for a saved record's inputs.

    Read-only: runs the same collection + scoring path the
    calculation used, with no caller task_data (scheduler-style
    calculations pass none, so those reproduce exactly). Records
    calculated from an import carry workbook task_data that cannot be
    recovered here, and inputs edited after calculation also move the
    result — so a recomputed breakdown is best-effort, while a stored
    breakdown is exact. Never writes.
    """
    counts, values = await _collect_deductions(
        db, user, formula, period_start, period_end
    )
    merged_data = _merge_kpi_data(values, counts, {})
    target_month_str = as_application_time(period_start).strftime("%Y-%m")
    _total, entries = await score_formula_categories_detailed(
        db, formula, formula.department_id, target_month_str, merged_data
    )
    return entries


# ==============================================================================
# 1. KPI Aggregation Engine 
# ==============================================================================
async def _resolve_default_formula_and_period(
    db: AsyncSession,
    user: User | None,
    period_start: datetime | None,
    period_end: datetime | None,
    period_type: PeriodType | None,
):
    if user is None or period_start is None or period_end is None or period_type is None:
        raise ValueError("User, date boundaries, and period type are required.")
    return await KPICalculationEngine.get_applicable_formula_and_period(
        db, user, period_start
    )


class KPICalculationEngine:
    
    @staticmethod
    def standardize_key(key_str: str) -> str:
        """
        🌟 SENIOR FIX: String Matching Bug
        Space အပိုများကို ဖယ်ရှား၍ စာလုံးအသေးသို့ ပြောင်းလဲပေးမည်။ 
        Excel Column များနှင့် Rule Name များ လွဲချော်မှုကို အပြည့်အဝ ကာကွယ်ပေးသည်။
        """
        return standardize_key(key_str)

    @staticmethod
    def get_grade(percentage: float) -> KPIStatus:
        """Determines the KPI Grade based on percentage performance."""
        if percentage >= 90.0: return KPIStatus.EXCELLENT
        elif percentage >= 80.0: return KPIStatus.VERY_GOOD
        elif percentage >= 60.0: return KPIStatus.GOOD
        elif percentage >= 40.0: return KPIStatus.FAIR
        else: return KPIStatus.POOR

    @staticmethod
    def evaluate_db_rules(cat_name: str, rules: list[KPIScoringRuleItem], evaluated_data: dict, max_score: float = 5.0) -> float:
        """
        Checks BOTH the Category Name (from Excel) AND the Rule Name (from System Workflow)
        to ensure no deductions are missed. Uses highest applicable deduction per rule.
        """
        category_key = standardize_key(cat_name)
        base_value = 0.0
        if category_key in evaluated_data:
            base_value = _parse_numeric(evaluated_data[category_key], category_key) or 0.0
        total_deduction = 0.0
        for rule_name, rule_items in _group_scoring_rules(rules).items():
            actual_value = base_value
            if rule_name and rule_name in evaluated_data:
                rule_value = _parse_numeric(evaluated_data[rule_name], rule_name)
                if rule_value is not None:
                    actual_value = max(base_value, rule_value)
            total_deduction += _score_rule_group(actual_value, rule_items)
        return max(0.0, float(max_score) - total_deduction)

    @staticmethod
    async def get_applicable_formula_and_period(db: AsyncSession, user: User, target_date: datetime, employment=None) -> tuple[KPIFormula | None, KPIPeriod | None]:
        """
        🌟 Fully Relational Connection:
        Period ကို ရှာမည် -> ထို Period တွင် Assign လုပ်ထားသော Assignment ကို ရှာမည် -> Formula ကို ဆွဲထုတ်မည်။
        """
        target_date = as_application_time(target_date)
        stmt_period = select(KPIPeriod).where(
            KPIPeriod.start_date <= target_date,
            KPIPeriod.end_date > target_date,
            KPIPeriod.is_deleted == False,
            # Paired with the create-time overlap block: CANCELLED
            # is dead everywhere — it neither blocks a new period
            # nor breaks calculation (a cancelled range cannot be
            # deleted, so counting it would poison its dates
            # forever). No behavior change for non-cancelled rows.
            KPIPeriod.status != KPIPeriodStatus.CANCELLED
        ).order_by(KPIPeriod.start_date.desc(), KPIPeriod.id)
        periods = (await db.execute(stmt_period)).scalars().all()
        if len(periods) > 1:
            raise ValueError("Multiple active KPI periods overlap the calculation date.")
        period = periods[0] if periods else None
        
        if period:
            stmt_assign = select(KPIAssignment).where(
                KPIAssignment.user_id == user.id,
                KPIAssignment.kpi_period_id == period.id,
                KPIAssignment.is_deleted == False
            ).order_by(KPIAssignment.created_at.desc(), KPIAssignment.id)
            assignments = (await db.execute(stmt_assign)).scalars().all()
            if len(assignments) > 1:
                raise ValueError("Multiple active KPI assignments matched the user and period.")
            assignment = assignments[0] if assignments else None
            
            if assignment:
                stmt_form = select(KPIFormula).options(selectinload(KPIFormula.scoring_rules)).where(
                    KPIFormula.id == assignment.kpi_formula_id,
                    KPIFormula.status == FormulaStatus.ACTIVE,
                    KPIFormula.is_active == True,
                    KPIFormula.is_deleted == False,
                )
                formula = (await db.execute(stmt_form)).scalars().first()
                if formula and await formula_applies_to_period(db, formula, period):
                    return formula, period

        if period is None:
            # No period contains the date — nothing period-based can
            # apply; the legacy month fallback is the only answer
            # (date-only calculation entry points rely on it).
            return await _find_fallback_formula(db, user, target_date.strftime("%Y-%m"), employment), period
        return await _find_fallback_formula_for_period(db, user, period, employment), period

    @staticmethod
    async def get_formula_for_period(db: AsyncSession, user: User, period: KPIPeriod, employment=None):
        """Period-explicit resolution (template download + uploads):
        the assignment for THIS period first, then the period
        fallback — all under the single applicability rule, with no
        date-based period re-derivation."""
        stmt_assign = select(KPIAssignment).where(
            KPIAssignment.user_id == user.id,
            KPIAssignment.kpi_period_id == period.id,
            KPIAssignment.is_deleted == False,
        ).order_by(KPIAssignment.created_at.desc(), KPIAssignment.id)
        assignments = (await db.execute(stmt_assign)).scalars().all()
        if len(assignments) > 1:
            raise ValueError("Multiple active KPI assignments matched the user and period.")
        assignment = assignments[0] if assignments else None
        if assignment:
            stmt_form = select(KPIFormula).options(
                selectinload(KPIFormula.scoring_rules)
            ).where(
                KPIFormula.id == assignment.kpi_formula_id,
                KPIFormula.status == FormulaStatus.ACTIVE,
                KPIFormula.is_active == True,
                KPIFormula.is_deleted == False,
            )
            formula = (await db.execute(stmt_form)).scalars().first()
            if formula and await formula_applies_to_period(db, formula, period):
                return formula
        return await _find_fallback_formula_for_period(db, user, period, employment)

    @staticmethod
    async def resolve_explicit_calculation_context(
        db: AsyncSession,
        context: KPICalculationContext,
    ) -> ResolvedKPICalculationContext:
        record = (
            await db.execute(
                select(KPIRecord)
                .options(
                    selectinload(KPIRecord.user),
                    selectinload(KPIRecord.period),
                    selectinload(KPIRecord.formula).selectinload(KPIFormula.scoring_rules),
                )
                .where(
                    KPIRecord.id == context.record_id,
                    KPIRecord.is_deleted.is_(False),
                )
            )
        ).scalars().first()
        if record is None:
            raise ValueError(KPI_RECORD_NOT_FOUND)
        _validate_context_record_ids(context, record)

        user = record.user
        period = record.period
        formula = record.formula
        _validate_explicit_record_entities(record, user, period, formula)
        period_range = _validated_record_period_range(record, period)
        await _validate_record_assignment(db, context, record)
        if not await formula_applies_to_period(db, formula, period):
            raise ValueError("KPI record formula is not effective for the selected period.")

        return ResolvedKPICalculationContext(
            user=user,
            record=record,
            period=period,
            formula=formula,
            period_start=period_range.start_inclusive,
            period_end=period_range.end_exclusive,
        )

    @staticmethod
    async def execute_kpi_calculation(
        db: AsyncSession,
        user: User | None = None,
        period_start: datetime | None = None,
        period_end: datetime | None = None,
        period_type: PeriodType | None = None,
        task_data: dict | None = None,
        *,
        context: KPICalculationContext | None = None,
        commit: bool = True,
        pending_notifications: list | None = None,
        formula: KPIFormula | None = None,
        period: KPIPeriod | None = None,
        department_name: str | None = None,
        period_locked: bool = False,
    ):
        """
        Core Engine: Aggregates tasks, parses text-based deductions, calculates target completion,
        and updates or creates the final KPI Record securely with Transaction rollback protection.

        Returns the saved KPIRecord on the plain path (None when no
        formula applied, the record is frozen/overridden, or the
        formula has TARGET categories with no TARGET actuals supplied
        — TARGET scores change only via upload); the
        explicit-context path returns the resolved record as before.
        Callers that ignore the return value are unaffected.

        formula + period: pre-resolved by the caller (the upload
        loop: validation already proved this formula applies to this
        user + period). When BOTH are given, the per-row
        re-resolution (period-by-date, assignment, formula,
        period links) is skipped. When either is missing, the
        engine resolves as before.
        department_name: pre-loaded name for formula.department_id
        (the upload loop loads it once per department).
        period_locked: the caller already holds the period row lock
        for this transaction (the upload loop locks once before the
        loop), so the per-row _ensure_period_open re-fetch is
        skipped. The lock is held to commit, so the status cannot
        change mid-loop.
        """
        user_id = user.id if user is not None else None
        if user_id is None and context is not None:
            user_id = context.user_id
        try:
            explicit_record_id = None
            if context is not None:
                resolved = await KPICalculationEngine.resolve_explicit_calculation_context(
                    db, context
                )
                user = resolved.user
                formula = resolved.formula
                period = resolved.period
                period_start = resolved.period_start
                period_end = resolved.period_end
                period_type = resolved.record.period_type
                explicit_record_id = resolved.record.id
            elif formula is None or period is None:
                formula, period = await _resolve_default_formula_and_period(
                    db, user, period_start, period_end, period_type
                )
            if not formula:
                logger.info("No active formula found for user %s", user_id)
                return None
            if missing_target_actuals(formula, task_data):
                # H1: TARGET actuals exist only in the monthly upload's
                # task_data. Any other recalculation (task review, weekly
                # or monthly rollup, explicit or bulk recalc) runs with
                # no actuals, so every TARGET category would score 0.0
                # and the stored record would be overwritten with the
                # TARGET score zeroed. TARGET formulas change only via
                # upload, so skip the save and keep the stored score —
                # same None return as the frozen/overridden path, which
                # all callers already handle.
                logger.info(
                    "Skipping KPI recalculation for user %s: formula '%s' "
                    "has TARGET categories but no TARGET actuals were "
                    "supplied.",
                    user_id,
                    formula.name,
                )
                return None
            counts, values = await _collect_deductions(db, user, formula, period_start, period_end)
            merged_data = _merge_kpi_data(
                values, counts, _strip_manual_timeliness(formula, task_data or {})
            )
            target_month_str = as_application_time(period_start).strftime("%Y-%m")
            # One Target load per (department, month) shared by
            # scoring and exceedance — the two passes used to run
            # the identical SELECT separately per row.
            targets = None
            if any(
                category.get("evaluation_type") == "TARGET"
                for category in (formula.categories or [])
            ):
                targets = await load_month_targets(
                    db, formula.department_id, target_month_str
                )
            total_score, category_breakdown = (
                await score_formula_categories_detailed(
                    db,
                    formula,
                    formula.department_id,
                    target_month_str,
                    merged_data,
                    targets=targets,
                )
            )
            weighted_max = formula_max_score(formula)
            percentage = 0.0 if weighted_max <= 0 else min(100.0, max(0.0, total_score / weighted_max * 100.0))
            if explicit_record_id is None:
                saved_record = await _save_kpi_record(
                    db, user, formula, period, period_type, period_start, period_end,
                    total_score, percentage,
                    department_name=department_name,
                    period_locked=period_locked,
                )
            else:
                saved_record = await _save_kpi_record(
                    db, user, formula, period, period_type, period_start, period_end,
                    total_score, percentage, explicit_record_id=explicit_record_id,
                )
            # Over-achievement is info-only: the score above stays
            # capped, while the excess is stored on the record and
            # notified once. Frozen/overridden skips save nothing.
            exceedances = []
            if saved_record is not None:
                exceedances = await target_category_exceedances(
                    db, formula, formula.department_id, target_month_str, merged_data,
                    targets=targets,
                )
                saved_record.exceeded_categories = exceedances
                # The breakdown IS the values this total was built
                # from, so sum(score * weight) == weighted_score by
                # construction for every newly calculated record.
                saved_record.category_scores = category_breakdown
            if commit:
                await db.commit()
            if saved_record is not None and user is not None:
                employee_name = f"{user.first_name} {user.last_name}".strip()
                if pending_notifications is not None:
                    # The caller owns the transaction: collect the
                    # notice and let the caller flush it AFTER its
                    # own commit. Sending here would persist via the
                    # notifier's own session even if the caller
                    # later rolls back (orphan notice + dedup
                    # suppressing the true notice on retry).
                    if any(entry.get("exceeded") for entry in exceedances):
                        pending_notifications.append({
                            "employee_id": user.id,
                            "employee_name": employee_name,
                            "period_type": period_type,
                            "period_start": period_start,
                            "exceedances": exceedances,
                        })
                else:
                    # After commit when possible, so a notice never
                    # lands for a record whose own transaction
                    # rolled back. Best-effort: a notice failure
                    # must never fail the calculation that saved.
                    if not commit:
                        logger.warning(
                            "Over-achievement notice sent before outer "
                            "commit for user %s: pass "
                            "pending_notifications to defer it",
                            user.id,
                        )
                    try:
                        await notify_overachievements(
                            db,
                            employee_id=user.id,
                            employee_name=employee_name,
                            period_type=period_type,
                            period_start=period_start,
                            exceedances=exceedances,
                        )
                    except Exception:
                        logger.exception(
                            "Over-achievement notice failed for user %s", user.id
                        )
            return resolved.record if explicit_record_id is not None else saved_record
        except Exception:
            await db.rollback()
            logger.exception("Critical error calculating KPI for user %s", user_id)
            raise

    @staticmethod
    async def calculate_monthly_kpi_for_user(db: AsyncSession, user: User, target_date: datetime, task_data: dict = None):
        """Helper to invoke monthly calculation logic correctly parsing dates"""
        period_range = calendar_period_range(PeriodType.MONTHLY, target_date)

        await KPICalculationEngine.execute_kpi_calculation(
            db,
            user,
            period_range.start_inclusive,
            period_range.end_exclusive,
            PeriodType.MONTHLY,
            task_data,
        )


# ==============================================================================
# 2. Support Helper Functions
# ==============================================================================
async def is_level_kpi_enabled(db: AsyncSession, level_name: str, department_id: UUID | None = None) -> bool:
    """Checks if KPI evaluation is administratively unblocked for a user level."""
    stmt = select(KPILevelSetting).where(KPILevelSetting.level_name == level_name)
    
    if department_id:
        stmt = stmt.where(KPILevelSetting.department_id == department_id)
        
    setting = (await db.execute(stmt)).scalars().first()
    return setting.is_enabled if setting else False


# ==============================================================================
# 3. Master Routing Operations
# ==============================================================================
async def trigger_kpi_recalculation(
    db: AsyncSession,
    user_level: str,
    user_id: UUID,
    target_date: datetime,
    department_id: UUID | None = None,
    *,
    commit: bool = True,
    pending_notifications: list | None = None,
):
    """Entry Point for on-the-fly recalculations whenever a task is processed."""
    
    stmt = select(User).options(
        selectinload(User.user_departments),
        selectinload(User.position)
    ).where(User.id == user_id)
    user = (await db.execute(stmt)).scalars().first()
    
    if not user: return

    period_range = calendar_period_range(PeriodType.MONTHLY, target_date)
    # KPI timing rule: the level/department gate reads employment AS
    # OF the recalc period's start, so a mid-period promotion's
    # current-period task review checks the OLD level setting (the
    # same state formula resolution will use). Caller-passed values
    # remain the fallback when history has nothing to say.
    employment = await employment_as_of(
        db, user, as_application_time(period_range.start_inclusive).date()
    )
    gate_level = employment.user_level or user_level
    gate_department_id = employment.department_id or department_id
    if not gate_department_id:
        if user.user_departments:
            gate_department_id = user.user_departments[0].department_id
        elif user.position:
            gate_department_id = user.position.department_id

    if not gate_department_id: return
    if not await is_level_kpi_enabled(db, gate_level, gate_department_id): return

    await KPICalculationEngine.execute_kpi_calculation(
        db,
        user,
        period_range.start_inclusive,
        period_range.end_exclusive,
        PeriodType.MONTHLY,
        commit=commit,
        pending_notifications=pending_notifications,
    )

async def calculate_custom_period_kpi(db: AsyncSession, user_id: UUID, start_date: datetime, end_date: datetime, task_data: dict = None):
    """Generates ad-hoc KPI records for custom manual evaluation scopes."""
    stmt = select(User).options(
        selectinload(User.user_departments),
        selectinload(User.position)
    ).where(User.id == user_id)
    user = (await db.execute(stmt)).scalars().first()
    
    if not user: return
    
    await KPICalculationEngine.execute_kpi_calculation(db, user, start_date, end_date, PeriodType.MONTHLY, task_data)