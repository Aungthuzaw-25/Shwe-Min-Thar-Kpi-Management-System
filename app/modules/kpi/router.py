import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import String, asc, cast, desc, or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import joinedload, selectinload

from app.core.dependencies import (
    enforce_department_scope,
    enforce_permission,
    enforce_user_scope,
    get_authorized_department_ids,
    get_current_user,
    has_effective_permission,
)
from app.core.timezone import APPLICATION_TIMEZONE
from app.core.idempotency import idempotency_guard
from app.database.connection import AsyncSessionLocal, get_db
from app.models.audit_log import AuditLog
from app.modules.departments.models import Department, UserDepartment
from app.modules.kpi import category_service as kpi_category_service
from app.modules.kpi import period_service
from app.modules.kpi import repo as kpi_repo
from app.modules.kpi import service as kpi_service
from app.modules.kpi.rule_suggestions import collect_rule_groups
from app.modules.kpi.formula_periods import (
    expand_month_range,
    find_overlap_warnings,
    resolve_period_refs,
)
from app.modules.kpi.engine import (
    KPICalculationContext,
    KPICalculationEngine,
    calculate_custom_period_kpi,
    formula_max_score,
)
from app.modules.kpi.models import (
    FormulaStatus,
    KPIFormula,
    KPIHistory,
    KPILevelSetting,
    KPIPeriodStatus,
    KPIRecord,
    PeriodType,
)
from app.modules.kpi.schemas import (
    BulkKpiCalculationRequest,
    CustomKpiCalculationRequest,
    ExplicitKpiCalculationRequest,
    KPIChartPoint,
    KPIChartResponse,
    KPIDeductionRequest,
    FormulaPeriodsUpdate,
    FormulaReviveRequest,
    KPIFormulaCreate,
    KPIFormulaResponse,
    KPIFormulaUpdate,
    KPIFreezeRequest,
    KPILevelSettingResponse,
    KPILevelSettingUpdate,
    KPIOverrideRequest,
    KPIRankingResponse,
    KPIRecordResponse,
    KpiReportSummaryResponse,
)
from app.modules.users.avatar import avatar_color_index, avatar_initials, avatar_url
from app.modules.users.models import User

# 🌟 1. Setup Production Logger
logger = logging.getLogger(__name__)

router = APIRouter()
ROLE_SUPER_ADMIN = "Super Admin"
# I1: ROLE_LEVEL_* constants deleted with the dead role names they
# carried — L0/L1 are membership levels, checked via user_departments.
ERR_FORMULA_NOT_FOUND = "Formula not found."
PERM_KPI_EDIT = "kpi.formula.edit"
PERM_KPI_VIEW = "kpi.view"
PERM_KPI_DELETE = "kpi.delete"
ERR_KPI_RECORD_NOT_FOUND = "KPI Record not found."
PERM_KPI_CALCULATE = "kpi.calculate"

# ==============================================================================
# 2. DEPENDENCIES: permission-key gates (E2 — the local RoleChecker
#    is deleted; routes are gated by catalog keys, except
#    require_report_access, the level-aware report scope, which stays)
# ==============================================================================
# E2: the local RoleChecker helpers are deleted with the role gates
# they served — every route here is now gated by a permission key
# (or by require_report_access, the level-aware report scope, which
# stays). ROLE_* constants remain for require_report_access.


async def require_report_access(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> User:
    """Allow report readers by role or by their assigned department level."""
    allowed_roles = {ROLE_SUPER_ADMIN, "Admin", "HR"}
    if current_user.role and current_user.role.name in allowed_roles:
        return current_user

    if current_user.role and current_user.role.name == "Department User":
        levels = (
            await db.execute(
                select(UserDepartment.user_level).where(
                    UserDepartment.user_id == current_user.id,
                    UserDepartment.is_deleted.is_(False),
                )
            )
        ).scalars().all()
        normalized_levels = {
            str(level).upper().replace("LEVEL ", "L") for level in levels
        }
        if normalized_levels.intersection({"L0", "L1"}):
            return current_user

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Not authorized to perform this action.",
    )


# ==============================================================================
# 🌟 3. SCHEMAS (Locally scoped for API responses)
# ==============================================================================
class DepartmentKPILevelUpdate(BaseModel):
    l0_enabled: bool
    l1_enabled: bool
    l2_enabled: bool

class AuditLogResponse(BaseModel):
    id: str
    timestamp: str
    admin_name: str
    actor_id: str | None = None
    avatar_url: str | None = None
    initials: str = "?"
    avatar_color_index: int = 0
    action: str
    table_name: str
    old_value: dict[str, Any]
    new_value: dict[str, Any]
    ip_address: str
    
    model_config = ConfigDict(from_attributes=True)


# ==============================================================================
# 1. Admin Setup: L0, L1, L2 KPI Settings
# ==============================================================================
@router.get('/settings', response_model=list[KPILevelSettingResponse], responses={500: {"description": "Internal Server Error"}})
async def get_kpi_settings(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, "system.settings.view")
    try:
        return await kpi_service.get_kpi_level_settings(db)
    except Exception as e:
        logger.exception(f"Failed to fetch KPI settings: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch KPI settings.")

@router.put('/settings/{level_name}', response_model=KPILevelSettingResponse, responses={500: {"description": "Internal Server Error"}})
async def update_kpi_setting(
    level_name: str,
    payload: KPILevelSettingUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, "system.settings.edit")
    try:
        return await kpi_service.update_kpi_level_setting(db, level_name, payload)
    except SQLAlchemyError as e:
        await db.rollback()
        logger.exception(f"Database error updating setting {level_name}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Database transaction failed while updating settings.")

@router.put('/settings/department/{department_id}/kpi-levels', tags=["KPI Admin Controls"], responses={500: {"description": "Internal Server Error"}})
async def update_targeted_department_levels(
    department_id: UUID,
    payload: DepartmentKPILevelUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, "system.settings.edit")
    await enforce_department_scope(db, current_user, department_id)
    try:
        levels_map = {
            "L0": payload.l0_enabled,
            "L1": payload.l1_enabled,
            "L2": payload.l2_enabled
        }
        
        stmt = select(KPILevelSetting).where(KPILevelSetting.department_id == department_id)
        existing_settings = (await db.execute(stmt)).scalars().all()
        existing_dict = {s.level_name: s for s in existing_settings}

        for level, is_enabled in levels_map.items():
            if level in existing_dict:
                existing_dict[level].is_enabled = is_enabled
            else:
                db.add(KPILevelSetting(
                    department_id=department_id, 
                    level_name=level, 
                    is_enabled=is_enabled
                ))
                
        await db.commit()
        return {
            "success": True,
            "department_id": str(department_id),
            **levels_map
        }
    except SQLAlchemyError as e:
        await db.rollback()
        logger.exception(f"Database error updating targeted department levels for {department_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update department level settings.")


async def _load_formula_in_scope(
    db: AsyncSession, current_user: User, formula_id: UUID
) -> KPIFormula:
    formula = await kpi_repo.get_formula_by_id(db, formula_id)
    if not formula or formula.is_deleted:
        raise HTTPException(status_code=404, detail=ERR_FORMULA_NOT_FOUND)
    await enforce_department_scope(db, current_user, formula.department_id)
    return formula


async def _authorized_active_user_ids(
    db: AsyncSession, current_user: User, requested_ids: list[UUID] | None = None
) -> list[UUID]:
    department_ids = await get_authorized_department_ids(db, current_user)
    stmt = select(User.id).where(User.is_active.is_(True), User.is_deleted.is_(False))
    if department_ids is not None:
        database_department_ids = [UUID(department_id) for department_id in department_ids]
        stmt = stmt.where(User.id.in_(select(UserDepartment.user_id).where(
            UserDepartment.department_id.in_(database_department_ids),
            UserDepartment.is_deleted.is_(False),
        )))
    if requested_ids:
        requested = set(requested_ids)
        allowed = set((await db.execute(stmt.where(User.id.in_(requested)))).scalars().all())
        if allowed != requested:
            raise HTTPException(status_code=403, detail="Access denied for this user's organizational scope.")
        return list(allowed)
    return list((await db.execute(stmt)).scalars().all())




async def _resolve_payload_periods(db, payload, *, can_create_periods: bool):
    """Resolve a save payload's period inputs (ids + YYYY-MM months
    + custom range) to existing period ids."""
    refs = list(payload.period_ids or [])
    month_range = getattr(payload, "period_month_range", None)
    if month_range is not None:
        refs.extend(
            f"{year:04d}-{month:02d}"
            for year, month in expand_month_range(
                month_range.start_month, month_range.end_month
            )
        )
    return await resolve_period_refs(
        db, refs, can_create_periods=can_create_periods
    )


async def _save_warnings(db, formula):
    """Overlap warnings for a just-saved formula's current links."""
    current = await kpi_service.current_period_ids(db, formula.id)
    return await find_overlap_warnings(db, formula, current)


async def _formula_response(db: AsyncSession, formula, warnings=None):
    """Attach the lifecycle fields (current period_ids, is_closed,
    and the one-word label closed | linked | unlinked | legacy) to
    the formula object; the response model serializes them. Save
    endpoints pass overlap warnings; reads default to none."""
    from app.modules.kpi.engine import formula_period_links

    formula_id = getattr(formula, "id", None)
    links = (
        await formula_period_links(db, formula_id)
        if formula_id is not None
        else []
    )
    current = [link.period_id for link in links if link.is_current]
    closed_at = getattr(formula, "closed_at", None)
    formula.period_ids = current
    formula.warnings = warnings or []
    formula.is_closed = closed_at is not None
    formula.lifecycle_status = (
        "closed" if closed_at is not None
        else "linked" if current
        else "unlinked" if links
        else "legacy"
    )
    return formula


# ==============================================================================
# 2. KPI Formulas
# ==============================================================================
@router.post('/formulas', response_model=KPIFormulaResponse, status_code=status.HTTP_201_CREATED, responses={500: {"description": "Internal Server Error"}})
async def create_kpi_formula(
    payload: KPIFormulaCreate, 
    db: AsyncSession = Depends(get_db), 
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, "kpi.formula.create")
    await enforce_department_scope(db, current_user, payload.department_id)
    try:
        # kpi.create is already enforced above, so auto-creating a
        # missing month here is always permitted for this caller.
        created = await kpi_service.create_kpi_formula(
            db, payload, can_create_periods=True
        )
        warnings = await _save_warnings(db, created)
        return await _formula_response(db, created, warnings=warnings)
    except SQLAlchemyError as e:
        await db.rollback()
        logger.exception(f"Error creating formula: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create KPI formula.")

@router.put('/formulas/{formula_id}', response_model=KPIFormulaResponse, responses={404: {"description": "Not Found"}, 500: {"description": "Internal Server Error"}})
async def edit_kpi_formula(
    formula_id: UUID,
    payload: KPIFormulaUpdate, 
    db: AsyncSession = Depends(get_db), 
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, PERM_KPI_EDIT)
    await _load_formula_in_scope(db, current_user, formula_id)
    try:
        # Auto-creating a missing month needs kpi.create separately;
        # without it the resolver reports the missing months instead.
        can_create = has_effective_permission(current_user, "kpi.formula.create")
        updated = await kpi_service.update_kpi_formula(
            db, formula_id, payload, can_create_periods=can_create
        )
        warnings = await _save_warnings(db, updated)
        return await _formula_response(db, updated, warnings=warnings)
    except SQLAlchemyError as e:
        await db.rollback()
        logger.exception(f"Error updating formula {formula_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update KPI formula.")

@router.get('/formulas', response_model=list[KPIFormulaResponse])
async def get_kpi_formulas(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, gt=0, le=500),
    db: AsyncSession = Depends(get_db), 
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, PERM_KPI_VIEW)
    formulas = await kpi_repo.get_all_formulas(db, skip=skip, limit=limit)
    department_ids = await get_authorized_department_ids(db, current_user)
    visible = formulas if department_ids is None else [formula for formula in formulas if str(formula.department_id) in department_ids]
    return [await _formula_response(db, formula) for formula in visible]

@router.post('/formulas/{formula_id}/score-preview', responses={404: {"description": "Not Found"}})
async def preview_formula_score(
    formula_id: UUID,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Score Preview/Simulator: sample inputs -> score, nothing saved.

    payload: {"inputs": {"<rule or category name>": number, ...},
              "target_month": "YYYY-MM" (optional, TARGET targets)}
    Reuses the engine's detailed scorer so preview == real calc.
    """
    enforce_permission(current_user, PERM_KPI_VIEW)
    formula = await _load_formula_in_scope(db, current_user, formula_id)
    if not formula:
        raise HTTPException(status_code=404, detail=ERR_FORMULA_NOT_FOUND)

    from app.modules.kpi.engine_helpers import (
        score_formula_categories_detailed,
        standardize_key,
    )

    raw_inputs = payload.get("inputs") or {}
    if not isinstance(raw_inputs, dict):
        raise HTTPException(status_code=400, detail="inputs must be an object.")
    merged = {}
    for key, value in raw_inputs.items():
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=400, detail=f"Input '{key}' must be a number."
            )
        import math

        if not math.isfinite(number):
            raise HTTPException(
                status_code=400, detail=f"Input '{key}' must be a finite number."
            )
        merged[standardize_key(str(key))] = number
    target_month = str(payload.get("target_month") or "")[:7]
    if len(target_month) != 7:
        from datetime import datetime

        target_month = datetime.now().strftime("%Y-%m")

    total, entries = await score_formula_categories_detailed(
        db, formula, formula.department_id, target_month, merged
    )
    max_total = sum(e["max_score"] * e["weight"] for e in entries)
    return {
        "formula_id": str(formula.id),
        "target_month": target_month,
        "total_score": round(total, 4),
        "max_total": round(max_total, 4),
        "percentage": round(total / max_total * 100, 2) if max_total else 0.0,
        "categories": [
            {
                "category": e["category"],
                "score": round(e["score"], 4),
                "max_score": e["max_score"],
                "weight": e["weight"],
                "weighted": round(e["score"] * e["weight"], 4),
            }
            for e in entries
        ],
        "saved": False,
    }


@router.put('/formulas/{formula_id}/toggle', response_model=KPIFormulaResponse, responses={404: {"description": "Not Found"}, 500: {"description": "Internal Server Error"}})
async def toggle_kpi_formula(
    formula_id: UUID,
    payload: KPIFormulaUpdate,
    db: AsyncSession = Depends(get_db), 
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, PERM_KPI_EDIT)
    try:
        formula = await _load_formula_in_scope(db, current_user, formula_id)
        if not formula:
            raise HTTPException(status_code=404, detail=ERR_FORMULA_NOT_FOUND)
            
        toggled = await kpi_repo.toggle_formula_status(db, formula, payload.is_active)
        return await _formula_response(db, toggled)
    except SQLAlchemyError as e:
        await db.rollback()
        logger.exception(f"Error toggling formula {formula_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to toggle formula status.")

# ------------------------------------------------------------------------------
# Formula State Workflow APIs (With DRY Helper)
# ------------------------------------------------------------------------------
async def _transition_formula_state(
    db: AsyncSession,
    formula_id: UUID,
    current_status: list[FormulaStatus],
    new_status: FormulaStatus,
    current_user: User,
) -> KPIFormula:
    """Helper method to handle repetitive state transitions safely."""
    try:
        formula = await _load_formula_in_scope(db, current_user, formula_id)
        if not formula:
            raise HTTPException(status_code=404, detail=ERR_FORMULA_NOT_FOUND)
            
        if formula.status not in current_status:
            valid_states = ", ".join([s.name for s in current_status])
            raise HTTPException(status_code=400, detail=f"Formula must be in [{valid_states}] to perform this action. Current status is {formula.status.name}.")

        old_status = formula.status
        formula.status = new_status
        # Audit trail for every workflow transition (submit / approve /
        # reject / activate / archive): who moved it, from what to what.
        # The same commit carries the status change and its audit row.
        db.add(AuditLog(
            user_id=current_user.id, action="FORMULA_STATUS_CHANGED",
            table_name="kpi_formulas", record_id=str(formula_id),
            old_value={"status": old_status.name},
            new_value={"status": new_status.name},
        ))
        await db.commit()
        await db.refresh(formula)
        return await _formula_response(db, formula)
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.exception(f"Database error transitioning formula {formula_id} to {new_status}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="State transition failed due to a database error.")

@router.post('/formulas/{formula_id}/submit', response_model=KPIFormulaResponse, responses={400: {"description": "Bad Request"}, 404: {"description": "Not Found"}, 500: {"description": "Internal Server Error"}})
async def submit_formula_for_review(formula_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, PERM_KPI_EDIT)
    return await _transition_formula_state(db, formula_id, [FormulaStatus.DRAFT], FormulaStatus.REVIEW, current_user)

@router.post('/formulas/{formula_id}/approve', response_model=KPIFormulaResponse, responses={400: {"description": "Bad Request"}, 404: {"description": "Not Found"}, 500: {"description": "Internal Server Error"}})
async def approve_formula(formula_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, PERM_KPI_EDIT)
    return await _transition_formula_state(db, formula_id, [FormulaStatus.REVIEW], FormulaStatus.APPROVED, current_user)

@router.post('/formulas/{formula_id}/reject', response_model=KPIFormulaResponse, responses={400: {"description": "Bad Request"}, 404: {"description": "Not Found"}, 500: {"description": "Internal Server Error"}})
async def reject_formula(formula_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, PERM_KPI_EDIT)
    return await _transition_formula_state(db, formula_id, [FormulaStatus.REVIEW], FormulaStatus.DRAFT, current_user)

@router.post('/formulas/{formula_id}/activate', response_model=KPIFormulaResponse, responses={400: {"description": "Bad Request"}, 404: {"description": "Not Found"}, 500: {"description": "Internal Server Error"}})
async def activate_formula(formula_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, PERM_KPI_EDIT)
    return await _transition_formula_state(db, formula_id, [FormulaStatus.APPROVED, FormulaStatus.ARCHIVED], FormulaStatus.ACTIVE, current_user)

@router.post('/formulas/{formula_id}/archive', response_model=KPIFormulaResponse, responses={400: {"description": "Bad Request"}, 404: {"description": "Not Found"}, 500: {"description": "Internal Server Error"}})
async def archive_formula(formula_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, PERM_KPI_EDIT)
    return await _transition_formula_state(db, formula_id, [FormulaStatus.ACTIVE, FormulaStatus.APPROVED], FormulaStatus.ARCHIVED, current_user)

@router.put('/formulas/{formula_id}/periods', response_model=KPIFormulaResponse, responses={404: {"description": "Not Found"}, 422: {"description": "Unknown period"}, 500: {"description": "Internal Server Error"}})
async def set_formula_periods(
    formula_id: UUID,
    payload: FormulaPeriodsUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Set the exact periods this formula applies to (link
    management without the versioning side effects of a full
    formula edit). Links leaving the set become history, never
    deleted rows."""
    enforce_permission(current_user, PERM_KPI_EDIT)
    formula = await _load_formula_in_scope(db, current_user, formula_id)
    if not formula:
        raise HTTPException(status_code=404, detail=ERR_FORMULA_NOT_FOUND)
    can_create = has_effective_permission(current_user, "kpi.formula.create")
    resolved = await _resolve_payload_periods(
        db, payload, can_create_periods=can_create
    )
    await kpi_service.set_formula_period_links(db, formula, resolved)
    db.add(AuditLog(
        user_id=current_user.id, action="FORMULA_PERIODS_UPDATED",
        table_name="kpi_formulas", record_id=str(formula.id),
        new_value={"period_ids": [str(pid) for pid in resolved]},
    ))
    await db.commit()
    await db.refresh(formula)
    warnings = await _save_warnings(db, formula)
    return await _formula_response(db, formula, warnings=warnings)


@router.post('/formulas/{formula_id}/close', response_model=KPIFormulaResponse, responses={400: {"description": "Bad Request"}, 404: {"description": "Not Found"}, 500: {"description": "Internal Server Error"}})
async def close_kpi_formula(
    formula_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Manually close a formula (the manual path for legacy
    formulas, which auto-close never touches). A closed formula
    applies nowhere; its rules stay untouched for a later revive."""
    enforce_permission(current_user, PERM_KPI_EDIT)
    formula = await _load_formula_in_scope(db, current_user, formula_id)
    if not formula:
        raise HTTPException(status_code=404, detail=ERR_FORMULA_NOT_FOUND)
    if formula.closed_at is not None:
        raise HTTPException(status_code=400, detail="This formula is already closed.")
    formula.closed_at = datetime.now(UTC)
    # Close historicizes every link by design; scored periods are
    # expected here, so the unlink-block does not apply.
    await kpi_service.set_formula_period_links(
        db, formula, [], allow_scored_unlink=True
    )
    db.add(AuditLog(
        user_id=current_user.id, action="FORMULA_CLOSED",
        table_name="kpi_formulas", record_id=str(formula.id),
        new_value={"manual": True},
    ))
    await db.commit()
    await db.refresh(formula)
    return await _formula_response(db, formula)


@router.post('/formulas/{formula_id}/revive', response_model=KPIFormulaResponse, responses={400: {"description": "Bad Request"}, 404: {"description": "Not Found"}, 422: {"description": "Period link required / unknown period"}, 500: {"description": "Internal Server Error"}})
async def revive_kpi_formula(
    formula_id: UUID,
    payload: FormulaReviveRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Bring a closed formula back: the SAME record and rules are
    reused — only the closure stamp clears and NEW period links
    are set (at least one is mandatory)."""
    enforce_permission(current_user, PERM_KPI_EDIT)
    formula = await _load_formula_in_scope(db, current_user, formula_id)
    if not formula:
        raise HTTPException(status_code=404, detail=ERR_FORMULA_NOT_FOUND)
    if formula.closed_at is None:
        raise HTTPException(status_code=400, detail="This formula is not closed, so it cannot be revived.")
    can_create = has_effective_permission(current_user, "kpi.formula.create")
    resolved = await _resolve_payload_periods(
        db, payload, can_create_periods=can_create
    )
    if not resolved:
        raise HTTPException(
            status_code=422,
            detail="Reviving a formula requires linking at least one period. Choose the period(s) it applies to.",
        )
    await kpi_service.set_formula_period_links(db, formula, resolved)
    formula.closed_at = None
    db.add(AuditLog(
        user_id=current_user.id, action="FORMULA_REVIVED",
        table_name="kpi_formulas", record_id=str(formula.id),
        new_value={"period_ids": [str(pid) for pid in resolved]},
    ))
    await db.commit()
    await db.refresh(formula)
    warnings = await _save_warnings(db, formula)
    return await _formula_response(db, formula, warnings=warnings)


@router.delete('/formulas/{formula_id}', status_code=status.HTTP_204_NO_CONTENT, responses={404: {"description": "Not Found"}, 500: {"description": "Internal Server Error"}})
async def delete_kpi_formula(formula_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, PERM_KPI_DELETE)
    try:
        formula = await _load_formula_in_scope(db, current_user, formula_id)
        if not formula:
            raise HTTPException(status_code=404, detail=ERR_FORMULA_NOT_FOUND)
            
        await db.delete(formula)
        await db.commit()
    except SQLAlchemyError as e:
        await db.rollback()
        logger.exception(f"Error deleting formula {formula_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete formula.")


# ==============================================================================
# 3. KPI Records & Available Categories Matrix Filtering
# ==============================================================================
@router.get('/records/monthly/{target_user_id}', response_model=list[KPIRecordResponse], responses={500: {"description": "Internal Server Error"}})
async def get_monthly_kpi_records(
    target_user_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, PERM_KPI_VIEW)
    await enforce_user_scope(db, current_user, target_user_id)
        
    try:
        return await kpi_service.get_kpi_records_by_user(db, target_user_id, "MONTHLY")
    except Exception as e:
        logger.exception(f"Failed to fetch monthly records for {target_user_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve records.")


@router.get('/categories/available', tags=["KPI Categories"])
async def get_available_kpi_categories(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, PERM_KPI_VIEW)
    categories = sorted(
        await kpi_category_service.get_eligible_kpi_categories_for_user(
            db, current_user.id
        )
    )
    if not categories:
        return {
            "categories": [],
            "message": "No active KPI categories are configured for your profile.",
        }
    return {"categories": categories}


@router.get('/rules/available', tags=["KPI Categories"])
async def get_available_kpi_rules(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Scoring-rule-name suggestions for the Formula Builder, grouped
    by category (see ``app/modules/kpi/rule_suggestions.py``).

    The Frontend filters client-side: standardize the picked category
    name and show the group whose standardized category matches it.
    Rule names are shared vocabulary across all active formulas (not
    scoped to the caller's department — the builder authors formulas
    for any department), plus the seeded attendance rules.
    """
    enforce_permission(current_user, PERM_KPI_VIEW)
    formulas = (
        await db.execute(
            select(KPIFormula)
            .options(selectinload(KPIFormula.scoring_rules))
            .where(
                KPIFormula.is_active.is_(True),
                KPIFormula.status == FormulaStatus.ACTIVE,
                KPIFormula.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    return {"groups": collect_rule_groups(formulas)}


# ==============================================================================
# 4. KPI Admin Controls: Freeze, Override & Deduction
# ==============================================================================
@router.get("/records/{record_id}/explanation", responses={404: {"description": "Not Found"}})
async def explain_kpi_record(
    record_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Score explanation: why this record got this score.

    Per category: score/max, weight, weighted points, points lost,
    and a plain Burmese line. Own record always; others need
    kpi.view within department scope.
    """
    from app.modules.kpi.models import KPIRecord

    record = await db.get(KPIRecord, record_id)
    if record is None or record.is_deleted:
        raise HTTPException(status_code=404, detail="Record not found.")
    if str(record.user_id) != str(current_user.id):
        enforce_permission(current_user, PERM_KPI_VIEW)
        department_ids = await get_authorized_department_ids(db, current_user)
        if department_ids is not None and str(record.department_id) not in department_ids:
            raise HTTPException(status_code=404, detail="Record not found.")

    breakdown = record.category_scores or []
    categories = []
    for entry in breakdown:
        score = float(entry.get("score", 0))
        max_score = float(entry.get("max_score", 5))
        weight = float(entry.get("weight", 0))
        lost = round((max_score - score) * weight, 4)
        name = entry.get("category", "")
        if lost <= 0:
            line = f"{name}: အမှတ်ပြည့် ရတယ် ({score:g}/{max_score:g})"
        else:
            line = (
                f"{name}: {score:g}/{max_score:g} ရတယ် — "
                f"အလေးချိန်အရ {lost:g} မှတ် လျော့တယ်"
            )
        categories.append({
            "category": name,
            "score": score,
            "max_score": max_score,
            "weight": weight,
            "weighted": round(score * weight, 4),
            "points_lost": lost,
            "explanation": line,
        })
    return {
        "record_id": str(record.id),
        "employee_name": record.employee_name,
        "total_score": record.weighted_score,
        "percentage": record.percentage,
        "categories": categories,
        "exceeded_categories": record.exceeded_categories or [],
        "has_breakdown": bool(breakdown),
    }


@router.put("/records/{record_id}/freeze", tags=["KPI Admin Controls"], responses={404: {"description": "Not Found"}, 409: {"description": "Conflict"}, 500: {"description": "Internal Server Error"}})
async def freeze_kpi_record(
    record_id: UUID, 
    payload: KPIFreezeRequest, 
    db: AsyncSession = Depends(get_db), 
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, PERM_KPI_EDIT)
    try:
        record = (await db.execute(
            select(KPIRecord).options(
                selectinload(KPIRecord.period), selectinload(KPIRecord.formula)
            ).where(KPIRecord.id == record_id)
        )).scalars().first()
        if not record:
            raise HTTPException(status_code=404, detail=ERR_KPI_RECORD_NOT_FOUND)
        await enforce_user_scope(db, current_user, record.user_id)
        if record.period and record.period.status in [KPIPeriodStatus.FINALIZED, KPIPeriodStatus.LOCKED, KPIPeriodStatus.CANCELLED]:
            raise HTTPException(status_code=409, detail="Finalized KPI records require the correction workflow.")

        record.is_frozen = payload.is_frozen
        await db.commit()
        return {"message": f"KPI Record is now {'Frozen' if payload.is_frozen else 'Unfrozen'}.", "is_frozen": record.is_frozen}
    except SQLAlchemyError as e:
        await db.rollback()
        logger.exception(f"Failed to freeze record {record_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Database error while freezing record.")

@router.put("/records/{record_id}/override", response_model=KPIRecordResponse, tags=["KPI Admin Controls"], responses={400: {"description": "Bad Request"}, 404: {"description": "Not Found"}, 500: {"description": "Internal Server Error"}})
async def override_kpi_record(
    record_id: UUID, 
    payload: KPIOverrideRequest, 
    db: AsyncSession = Depends(get_db), 
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, PERM_KPI_EDIT)
    try:
        record = (await db.execute(
            select(KPIRecord).options(
                selectinload(KPIRecord.period), selectinload(KPIRecord.formula)
            ).where(KPIRecord.id == record_id)
        )).scalars().first()
        if not record:
            raise HTTPException(status_code=404, detail=ERR_KPI_RECORD_NOT_FOUND)
        await enforce_user_scope(db, current_user, record.user_id)
        period_service.ensure_kpi_record_editable(record)
        if record.is_frozen:
            raise HTTPException(status_code=400, detail="This KPI is frozen and cannot be modified. Unfreeze it first.")

        # Edge case validation
        if payload.new_score < 0:
            raise HTTPException(status_code=400, detail="Override score cannot be negative.")

        old_score = float(record.weighted_score or 0.0)
        old_pct = float(record.percentage or 0.0)
        old_status = record.status_bucket

        max_score = formula_max_score(record.formula) if record.formula else 5.0
        if payload.new_score > max_score:
            raise HTTPException(status_code=400, detail=f"Override score cannot exceed {max_score}.")
        record.weighted_score = payload.new_score
        record.percentage = 0.0 if max_score <= 0 else (payload.new_score / max_score) * 100
        record.status_bucket = KPICalculationEngine.get_grade(record.percentage)
        record.is_overridden = True
        record.override_reason = payload.reason

        db.add(KPIHistory(
            kpi_record_id=record.id,
            changed_by_id=current_user.id,
            old_percentage=old_pct,
            new_percentage=float(record.percentage),
            old_weighted_score=old_score,
            new_weighted_score=float(record.weighted_score),
            old_status=old_status,
            new_status=record.status_bucket,
            reason=payload.reason,
        ))
        db.add(AuditLog(
            user_id=current_user.id,
            action="UPDATE_KPI_OVERRIDE",
            table_name="kpi_records",
            record_id=str(record.id),
            old_value={"score": old_score, "percentage": old_pct},
            new_value={"score": float(record.weighted_score), "percentage": float(record.percentage), "reason": payload.reason}
        ))

        await db.commit()
        await db.refresh(record)
        return record
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.exception(f"Database error overriding KPI {record_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Transaction failed while overriding KPI.")

@router.put("/records/{record_id}/deduct", response_model=KPIRecordResponse, tags=["KPI Admin Controls"], responses={400: {"description": "Bad Request"}, 404: {"description": "Not Found"}, 500: {"description": "Internal Server Error"}})
async def deduct_kpi_record(
    record_id: UUID, 
    payload: KPIDeductionRequest, 
    db: AsyncSession = Depends(get_db), 
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, PERM_KPI_EDIT)
    try:
        record = (await db.execute(
            select(KPIRecord).options(
                selectinload(KPIRecord.period), selectinload(KPIRecord.formula)
            ).where(KPIRecord.id == record_id)
        )).scalars().first()
        if not record:
            raise HTTPException(status_code=404, detail=ERR_KPI_RECORD_NOT_FOUND)
        await enforce_user_scope(db, current_user, record.user_id)
        period_service.ensure_kpi_record_editable(record)
        if record.is_frozen:
            raise HTTPException(status_code=400, detail="This KPI is frozen and cannot be modified.")

        old_score = float(record.weighted_score or 0.0)
        old_status = record.status_bucket
        
        # Explicit edge case handling for logical constraints
        if payload.deduct_points < 0:
            raise HTTPException(status_code=400, detail="Deduction points must be a positive number.")
        if old_score - payload.deduct_points < 0:
            raise HTTPException(status_code=400, detail=f"Cannot deduct {payload.deduct_points} points. Current score is only {old_score}.")

        old_pct = float(record.percentage or 0.0)

        record.weighted_score = max(0.0, record.weighted_score - payload.deduct_points)
        max_score = formula_max_score(record.formula) if record.formula else 5.0
        record.percentage = 0.0 if max_score <= 0 else (record.weighted_score / max_score) * 100
        record.status_bucket = KPICalculationEngine.get_grade(record.percentage)
        record.is_overridden = True
        
        existing_reason = f"{record.override_reason} | " if record.override_reason else ""
        record.override_reason = f"{existing_reason}Deducted {payload.deduct_points} pts: {payload.reason}"

        db.add(KPIHistory(
            kpi_record_id=record.id,
            changed_by_id=current_user.id,
            old_percentage=old_pct,
            new_percentage=float(record.percentage),
            old_weighted_score=old_score,
            new_weighted_score=float(record.weighted_score),
            old_status=old_status,
            new_status=record.status_bucket,
            reason=payload.reason,
        ))
        db.add(AuditLog(
            user_id=current_user.id,
            action="UPDATE_KPI_DEDUCT",
            table_name="kpi_records",
            record_id=str(record.id),
            old_value={"score": old_score, "percentage": old_pct},
            new_value={"score": float(record.weighted_score), "percentage": float(record.percentage), "reason": payload.reason}
        ))

        await db.commit()
        await db.refresh(record)
        return record
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.exception(f"Database error deducting KPI {record_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Transaction failed while deducting from KPI.")


# ==============================================================================
# 5. Dashboard: Ranking (Leaderboard) - O(1) N+1 Fix
# ==============================================================================
@router.get('/dashboard/ranking', response_model=list[KPIRankingResponse], tags=["Dashboard"], responses={500: {"description": "Internal Server Error"}})
async def get_kpi_ranking(
    period_type: PeriodType = PeriodType.MONTHLY,
    limit: int = Query(10, gt=0, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    year: int | None = Query(None, ge=1900, le=9999),
):
    """Leaderboard. Without ``year``: the current period, as before —
    but departed employees are no longer filtered out (historical
    records count). With ``year``: that calendar year's records
    (the year view), including people who have since left or whose
    accounts were removed; their names come from the record
    snapshots and they carry the Resigned label data.
    """
    enforce_permission(current_user, PERM_KPI_VIEW)
    try:
        # Direct (non-HTTP) callers may receive the Query default
        # object itself; only a real int is a year filter.
        if not isinstance(year, int):
            year = None
        authorized_department_ids = await get_authorized_department_ids(db, current_user)

        stmt = select(KPIRecord).options(
            joinedload(KPIRecord.user).selectinload(User.user_departments)
        ).where(
            KPIRecord.period_type == period_type,
            KPIRecord.is_deleted == False,
        )
        if year is not None:
            stmt = stmt.where(
                KPIRecord.period_start >= datetime(year, 1, 1, tzinfo=APPLICATION_TIMEZONE),
                KPIRecord.period_start < datetime(year + 1, 1, 1, tzinfo=APPLICATION_TIMEZONE),
            )
        else:
            today = datetime.now(APPLICATION_TIMEZONE).date()
            start_date = today.replace(day=1) if period_type == PeriodType.MONTHLY else today
            stmt = stmt.where(KPIRecord.period_start >= start_date)
        if authorized_department_ids is not None:
            stmt = stmt.where(KPIRecord.department_id.in_(authorized_department_ids))

        stmt = stmt.order_by(
            desc(KPIRecord.weighted_score), KPIRecord.user_id, KPIRecord.id
        ).limit(limit)

        records = (await db.execute(stmt)).scalars().all()

        # 🌟 O(1) Bulk fetch departments to eliminate N+1 loop query
        dept_ids = {r.department_id for r in records if r.department_id is not None}
        department_map = {}
        if dept_ids:
            dept_stmt = select(Department.id, Department.name).where(Department.id.in_(dept_ids))
            depts = (await db.execute(dept_stmt)).all()
            department_map = {d.id: d.name for d in depts}

        # Records whose account is gone resolve their display id via
        # the departed-identity registry.
        identity_ids = {
            getattr(r, "departed_identity_id", None)
            for r in records
            if r.user_id is None
            and getattr(r, "departed_identity_id", None) is not None
        }
        identity_map = {}
        if identity_ids:
            from app.models.departed_identity import DepartedIdentity

            ident_stmt = select(DepartedIdentity).where(
                DepartedIdentity.id.in_(identity_ids)
            )
            identity_map = {
                i.id: i for i in (await db.execute(ident_stmt)).scalars().all()
            }

        ranking_list = []
        for index, record in enumerate(records):
            dept_name = "Unknown"
            snapshot_dept = getattr(record, "department_name", None)
            if record.department_id is not None:
                dept_name = department_map.get(
                    record.department_id, snapshot_dept or "Unknown"
                )
            elif snapshot_dept:
                dept_name = snapshot_dept

            identity = identity_map.get(getattr(record, "departed_identity_id", None))
            if record.user is not None:
                user_id = record.user_id
                user_name = f"{record.user.first_name} {record.user.last_name}"
            elif identity is not None:
                user_id = identity.original_user_id
                user_name = record.employee_name or identity.employee_name
            else:
                # No account and no identity (should not happen after
                # the retention flows); skip rather than break the board.
                continue

            ranking_list.append(KPIRankingResponse(
                user_id=user_id,
                user_name=user_name,
                department_name=dept_name,
                total_score=record.weighted_score,
                percentage=record.percentage,
                grade=record.status_bucket.value if hasattr(record.status_bucket, 'value') else str(record.status_bucket),
                rank=index + 1,
                resigned_at=getattr(record, "employee_resigned_at", None),
                is_departed=getattr(record, "employee_resigned_at", None) is not None,
            ))

        return ranking_list
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Dashboard ranking generation failed: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to generate leaderboard.")


def _normalize_report_period_type(period_type: str) -> str:
    try:
        return PeriodType(period_type.strip().upper()).value
    except (AttributeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="period_type must be one of: DAILY, WEEKLY, MONTHLY.",
        ) from exc


@router.get('/reports/summary', response_model=KpiReportSummaryResponse, tags=["Reports"], responses={422: {"description": "Unprocessable Entity"}, 500: {"description": "Internal Server Error"}})
async def get_kpi_summary_report(
    period_type: str = Query(..., description="e.g., DAILY, WEEKLY, MONTHLY"),
    department_id: UUID | None = Query(None, description="Filter by Department"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_report_access)
):
    enforce_permission(current_user, "report.view")
    normalized_period_type = _normalize_report_period_type(period_type)
    authorized_department_ids = await get_authorized_department_ids(db, current_user)
    if department_id is not None:
        await enforce_department_scope(db, current_user, department_id)
    try:
        return await kpi_service.KpiReportService.generate_summary_report(
            db=db, 
            period_type=normalized_period_type,
            department_id=department_id,
            department_ids=(
                authorized_department_ids if department_id is None else None
            ),
        )
    except Exception as e:
        logger.exception(f"Failed to generate summary report: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to generate report.")


# ==============================================================================
# 8. Custom API: Calculate with exact date
# ==============================================================================
async def run_custom_kpi_background(user_ids: list[UUID], start_date: datetime, end_date: datetime):
    """
    Background worker function that runs calculation non-blocking using a dedicated DB session.
    """
    try:
        async with AsyncSessionLocal() as bg_db:
            for uid in user_ids:
                try:
                    await calculate_custom_period_kpi(
                        db=bg_db, 
                        user_id=uid, 
                        start_date=start_date, 
                        end_date=end_date
                    )
                    await bg_db.commit()
                except Exception as e:
                    await bg_db.rollback()
                    # 🌟 FIX: Detailed traceback logging instead of basic print.
                    logger.exception(f"[Custom KPI Worker] Calculation failed for User {uid}. Reason: {str(e)}", exc_info=True)
    except Exception as connection_error:
        # Edge condition: What if AsyncSessionLocal fails to connect completely?
        logger.critical(f"[Custom KPI Worker] Fatal Database Connection Error: {str(connection_error)}", exc_info=True)


@router.post('/calculate/custom', dependencies=[Depends(idempotency_guard)], tags=["KPI Engine"], responses={400: {"description": "Bad Request"}, 403: {"description": "Forbidden"}, 500: {"description": "Internal Server Error"}})
async def trigger_custom_calculation(
    payload: CustomKpiCalculationRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, PERM_KPI_CALCULATE)
    try:
        user_ids = await _authorized_active_user_ids(db, current_user)
        
        if not user_ids:
            raise HTTPException(status_code=400, detail="No active users found to calculate KPIs for.")
            
        # Ensure start date is before end date
        if payload.start_date >= payload.end_date:
            raise HTTPException(status_code=400, detail="Start date must be strictly before end date.")

        background_tasks.add_task(
            run_custom_kpi_background, 
            user_ids, 
            payload.start_date.replace(tzinfo=None), 
            payload.end_date.replace(tzinfo=None)
        )
                
        return {"message": "Custom calculation triggered successfully and is running in the background."}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error triggering background KPI calculation: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to initialize background task.")


@router.post('/calculate/explicit', dependencies=[Depends(idempotency_guard)], tags=["KPI Engine"], responses={404: {"description": "Not Found"}, 422: {"description": "Unprocessable Entity"}})
async def calculate_kpi_record_explicitly(
    payload: ExplicitKpiCalculationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    enforce_permission(current_user, PERM_KPI_CALCULATE)
    record = await db.get(KPIRecord, payload.record_id)
    if record is None or record.is_deleted:
        raise HTTPException(status_code=404, detail=ERR_KPI_RECORD_NOT_FOUND)
    await enforce_user_scope(db, current_user, record.user_id)

    context = KPICalculationContext(**payload.model_dump())
    try:
        await KPICalculationEngine.execute_kpi_calculation(db, context=context)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return {
        "record_id": str(payload.record_id),
        "detail": "Explicit KPI calculation completed.",
    }


# ==============================================================================
# 9. Audit Logs Extraction API
# ==============================================================================

@router.post('/calculate', dependencies=[Depends(idempotency_guard)], tags=["KPI Engine"], responses={400: {"description": "Bad Request"}, 403: {"description": "Forbidden"}})
async def bulk_calculate_endpoint(
    payload: BulkKpiCalculationRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Bulk KPI calculation for multiple users.
    If `user_ids` is empty, all active users are targeted.
    """
    enforce_permission(current_user, PERM_KPI_CALCULATE)
    # Resolve target users only after validating their server-side department scope.
    target_user_ids = await _authorized_active_user_ids(db, current_user, payload.user_ids)

    if not target_user_ids:
        raise HTTPException(status_code=400, detail="No users found for KPI calculation.")

    # Validate dates
    if payload.start_date >= payload.end_date:
        raise HTTPException(status_code=400, detail="Start date must be before end date.")

    if payload.run_in_background:
        background_tasks.add_task(
            kpi_service.run_bulk_kpi_calculation_background,
            target_user_ids,
            payload.start_date.replace(tzinfo=None),
            payload.end_date.replace(tzinfo=None),
        )
        return {"detail": "Bulk KPI calculation started in background."}

    result = await kpi_service.bulk_calculate_kpis(
        db,
        target_user_ids,
        payload.start_date.replace(tzinfo=None),
        payload.end_date.replace(tzinfo=None),
    )
    return result

@router.get('/audit-logs', response_model=list[AuditLogResponse], tags=["Audit Logs"], responses={500: {"description": "Internal Server Error"}})
async def get_system_audit_logs(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    search: str | None = Query(None, max_length=200),
    action: str | None = Query(None, max_length=50),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    # E2: was SA-only by role; now the catalog key system.audit.view
    # (previously dormant) is the gate. Admin does not hold it by
    # default, so Admin access does not change.
    enforce_permission(current_user, "system.audit.view")
    try:
        stmt = _audit_log_query(action, search)
        stmt = (
            stmt.order_by(desc(AuditLog.created_at), desc(AuditLog.id))
            .offset(offset)
            .limit(limit)
        )

        result = await db.execute(stmt)
        rows = result.all()

        return [_serialize_audit_log(log, admin) for log, admin in rows]
    except Exception as e:
        logger.exception(f"Error fetching audit logs: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve audit logs.")


def _audit_log_query(action: str | None, search: str | None):
    stmt = select(AuditLog, User).outerjoin(User, AuditLog.user_id == User.id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if search:
        term = f"%{search.strip()}%"
        actor_name = User.first_name + " " + User.last_name
        stmt = stmt.where(
            or_(
                actor_name.ilike(term),
                AuditLog.action.ilike(term),
                AuditLog.table_name.ilike(term),
                AuditLog.ip_address.ilike(term),
                cast(AuditLog.old_value, String).ilike(term),
                cast(AuditLog.new_value, String).ilike(term),
            )
        )
    return stmt


def _serialize_audit_log(log: AuditLog, admin: User | None) -> AuditLogResponse:
    admin_name = f"{admin.first_name} {admin.last_name}" if admin else "System Auto"
    return AuditLogResponse(
        id=str(log.id),
        timestamp=f"{log.created_at.isoformat()}Z" if log.created_at else "",
        admin_name=admin_name,
        actor_id=str(admin.id) if admin else None,
        avatar_url=(
            avatar_url(admin.avatar_path, admin.avatar_updated_at) if admin else None
        ),
        initials=avatar_initials(admin_name, admin.email) if admin else "?",
        avatar_color_index=avatar_color_index(admin.id) if admin else 0,
        action=log.action,
        table_name=log.table_name,
        old_value=log.old_value or {},
        new_value=log.new_value or {},
        ip_address=log.ip_address or "Unknown",
    )