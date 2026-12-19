"""Stage 1+2 task-category tagging (Zenn model, 2026-12-17).

A task carries a structured tag to its formula category:
``tasks.category_id`` (kpi_categories lookup) + ``tasks.formula_id``
(the formula the category was picked from), so a later category
rename cannot orphan the task. The name string stays for display.

A review deduction carries ``task_reviews.deduction_rule_id`` (FK to
a kpi_scoring_rule_items row of that rule group) alongside the
human reason text in comments. The engine prefers the FK; old rows
fall back to parsing the comment.
"""
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.kpi.category_service import (
    _formula_categories,
    get_eligible_kpi_formulas_for_user,
)
from app.modules.kpi.models import KpiCategory, KPIScoringRuleItem


async def resolve_category_id(db: AsyncSession, category_name: str | None):
    """Get-or-create the kpi_categories lookup row for a name."""
    if not category_name or not str(category_name).strip():
        return None
    name = str(category_name).strip()
    row = (
        await db.execute(select(KpiCategory).where(KpiCategory.name == name))
    ).scalars().first()
    if row is None:
        row = KpiCategory(id=uuid4(), name=name)
        db.add(row)
        await db.flush()
    return row.id


async def resolve_formula_id(
    db: AsyncSession,
    owner_id,
    category_name: str | None,
    formula_id=None,
    formulas=None,
):
    """The formula the category belongs to: the explicitly picked one,
    else the owner's single eligible formula containing the category.
    Ambiguous (0 or 2+ matches) stays None rather than guessing."""
    if not owner_id or not category_name:
        return None
    if formulas is None:
        formulas = await get_eligible_kpi_formulas_for_user(
            db, UUID(str(owner_id))
        )
    if formula_id:
        # Cyber follow-up: an explicit formula_id must exist and be in
        # the owner's eligible set — never tag a task to a formula
        # outside the owner's department/level scope.
        wanted = UUID(str(formula_id))
        return wanted if any(f.id == wanted for f in formulas) else None
    matches = [
        formula
        for formula in formulas
        if str(category_name).strip() in _formula_categories(formula)
    ]
    return matches[0].id if len(matches) == 1 else None


async def resolve_task_tag(
    db: AsyncSession, owner_id, category_name, formula_id=None, formulas=None
):
    """Return (category_id, formula_id) for a task being created."""
    category_id = await resolve_category_id(db, category_name)
    resolved_formula_id = await resolve_formula_id(
        db, owner_id, category_name, formula_id, formulas=formulas
    )
    return category_id, resolved_formula_id


async def resolve_deduction_rule_id(
    db: AsyncSession,
    rule_name: str | None,
    formula_id=None,
    category_name: str | None = None,
):
    """FK to a scoring-rule row of the named rule group. Bands of one
    rule share rule_name, so any band row identifies the group; the
    formula (when known) and category narrow the match."""
    if not rule_name or not str(rule_name).strip():
        return None
    query = select(KPIScoringRuleItem).where(
        KPIScoringRuleItem.rule_name == str(rule_name).strip()
    )
    if formula_id:
        query = query.where(KPIScoringRuleItem.formula_id == UUID(str(formula_id)))
    if category_name:
        query = query.where(
            KPIScoringRuleItem.category_name == str(category_name).strip()
        )
    row = (await db.execute(query)).scalars().first()
    return row.id if row is not None else None
