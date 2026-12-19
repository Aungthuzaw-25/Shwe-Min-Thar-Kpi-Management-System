import json
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.modules.departments.models import UserDepartment
from app.modules.kpi.models import FormulaStatus, KPIFormula
from app.modules.users.models import Position, User


def _normalized_level(value) -> str:
    from app.core.normalize import normalize_level

    return normalize_level(value) or ""


def _normalized_name(value) -> str:
    from app.core.normalize import normalize_key

    return normalize_key(value)


# Kinds fed by month-end Admin Excel / auto timeliness — never
# pickable for a task (Zenn model). Only CUSTOM categories appear
# in the L2 task category picker.
TASK_PICKER_EXCLUDED_KINDS = {"ATTENDANCE", "DISCIPLINE", "TARGET", "TIMELINESS"}

# Legacy formulas saved before kind existed carry no kind — the
# name is the only signal. Excel/auto categories must never appear
# in the personal-task picker even then (Zenn screenshot bug:
# အချိန်မီတင်ပြခြင်း showed in Log Personal Task).
_PICKER_EXCLUDED_NAME_MARKERS = (
    "အချိန်မှီ",
    "အချိန်မီ",
    "နောက်ကျ",
    "timeliness",
    "late submission",
    "attendance",
    "တက်ရောက်",
    "discipline",
    "compliance",
    "စည်းကမ်း",
)


def _picker_excluded_by_name(name: str) -> bool:
    normalized = _normalized_name(name)
    return any(marker in normalized for marker in _PICKER_EXCLUDED_NAME_MARKERS)


def _formula_categories(formula: KPIFormula) -> set[str]:
    raw_categories = formula.categories
    if isinstance(raw_categories, str):
        try:
            raw_categories = json.loads(raw_categories)
        except json.JSONDecodeError:
            return set()
    if not isinstance(raw_categories, list):
        return set()

    names = set()
    for category in raw_categories:
        kind = (
            category.get("kind")
            if isinstance(category, dict)
            else getattr(category, "kind", None)
        )
        if str(kind or "CUSTOM").upper() in TASK_PICKER_EXCLUDED_KINDS:
            continue
        name = category.get("name") if isinstance(category, dict) else getattr(category, "name", None)
        if isinstance(name, str) and name.strip():
            if not kind and _picker_excluded_by_name(name):
                continue
            names.add(name.strip())
    return names


async def get_eligible_kpi_formulas_for_user(
    db: AsyncSession, user_id: UUID
) -> list[KPIFormula]:
    """Return the ACTIVE formulas matching a user's current context.

    One matching implementation shared by the category union (self-task
    modal) and the per-formula picker (assign-task modal): same department
    + level + ACTIVE + not deleted, position match else no-position
    fallback. An empty list means the user has no matching formula.
    """
    user = await db.get(User, user_id)
    if not user or not user.is_active or user.is_deleted or not user.position_id:
        return []

    department_link = (
        await db.execute(
            select(UserDepartment)
            .where(UserDepartment.user_id == user_id)
            .where(UserDepartment.is_deleted.is_(False))
            .order_by(UserDepartment.department_id)
        )
    ).scalars().first()
    if not department_link:
        return []

    position = await db.get(Position, user.position_id)
    if not position or not position.is_active or position.is_deleted:
        return []
    position_name = _normalized_name(position.name if position else "")
    formulas = (
        await db.execute(
            select(KPIFormula).where(
                KPIFormula.department_id == department_link.department_id,
                KPIFormula.user_level == _normalized_level(department_link.user_level),
                KPIFormula.is_active.is_(True),
                KPIFormula.status == FormulaStatus.ACTIVE,
                KPIFormula.is_deleted.is_(False),
            )
        )
    ).scalars().all()

    matching_formulas = []
    fallback_formulas = []
    for formula in formulas:
        formula_position_name = _normalized_name(formula.position_name)
        position_matches = (
            formula.position_id == user.position_id
            or (formula_position_name and formula_position_name == position_name)
        )
        if position_matches:
            matching_formulas.append(formula)
        elif not formula.position_id and not formula_position_name:
            fallback_formulas.append(formula)

    return matching_formulas or fallback_formulas


async def get_eligible_kpi_categories_for_user(
    db: AsyncSession, user_id: UUID, formulas=None
) -> set[str]:
    """Return canonical KPI categories configured for a user's current context."""
    selected_formulas = (
        formulas
        if formulas is not None
        else await get_eligible_kpi_formulas_for_user(db, user_id)
    )
    formula_names = {
        name
        for formula in selected_formulas
        for name in _formula_categories(formula)
    }
    if not formula_names:
        return set()

    # Formula JSON is the authoritative configuration. KpiCategory is a
    # compatibility lookup maintained when formulas are saved, but requiring
    # a matching lookup row here would hide valid legacy/admin-defined
    # categories from employees.
    return formula_names
