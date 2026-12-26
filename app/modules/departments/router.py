from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.cache import cached_json
from app.core.dependencies import (
    enforce_department_scope,
    enforce_permission,
    enforce_user_scope,
    get_current_user,
)
from app.core.permission_versions import bump_user_permissions_version
from app.database.connection import get_db
from app.modules.departments import repo as department_repo
from app.modules.departments.models import Department, UserDepartment
from app.modules.departments.schemas import (
    AssignUserRequest,
    DepartmentCreate,
    DepartmentResponse,
    DepartmentUpdate,
    PositionInDepartment,
)
from app.modules.tasks.models.task import Task
from app.modules.tasks.models.task_history import TaskHistory
from app.modules.users import permission_repo
from app.modules.users.avatar import avatar_color_index, avatar_initials, avatar_url
from app.modules.users.employment_history import (
    demote_previous_department_head,
    department_name,
    normalize_level,
    position_name,
    record_employment_change,
)
from app.modules.users.models import Position, User
from app.utils.audit import log_audit_trail

router = APIRouter()

DEPARTMENT_VIEW_PERMISSION = "department.view"
PERM_DEPARTMENT_EDIT = "department.edit"
DEPARTMENT_NOT_FOUND = "Department not found."


async def _current_employment(db: AsyncSession, user: User) -> tuple:
    """(department_id, department_name, position_id, position_name,
    level) from live membership/position — the old_* side of an
    employment-history row."""
    membership = (
        await db.execute(
            select(UserDepartment).where(
                UserDepartment.user_id == user.id,
                UserDepartment.is_deleted.is_(False),
            )
        )
    ).scalars().first()
    return (
        membership.department_id if membership else None,
        await department_name(db, membership.department_id if membership else None),
        user.position_id,
        await position_name(db, user.position_id),
        normalize_level(membership.user_level) if membership else None,
    )

@router.post(
    "/",
    response_model=DepartmentResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        400: {"description": "Department name is already in use"},
        422: {"description": "Invalid department data"},
    },
)
async def create_department(payload: DepartmentCreate, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, "department.create")
    existing_dept = await department_repo.get_department_by_name(db, payload.name)
    if existing_dept:
        raise HTTPException(status_code=400, detail="This department name is already in use.")

    try:
        dept = await department_repo.create_department(
            db, payload.model_dump(), commit=False
        )
        await log_audit_trail(
            db, current_user.id, "DEPARTMENT_CREATED", "departments",
            str(dept.id), None, {"name": dept.name}, commit=False,
        )
        await db.commit()
        await db.refresh(dept)
        dept.member_count = 0  # freshly created: provably no members yet
        return dept
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=400, detail="Invalid data provided for department creation.")

# 🌟 PERFORMANCE FIX: Added skip and limit for pagination to prevent memory overload
@router.get("/", response_model=list[DepartmentResponse])
async def get_departments(
    is_active: bool | None = Query(True),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, gt=0, le=500),
    sort: Literal["member_count_desc", "member_count_asc"] = "member_count_desc",
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, DEPARTMENT_VIEW_PERMISSION)
    # Literal already 422s unknown values through FastAPI; this
    # guard covers direct/programmatic callers the same way.
    if sort not in ("member_count_desc", "member_count_asc"):
        raise HTTPException(
            status_code=422,
            detail="sort must be member_count_desc or member_count_asc.",
        )
    scope_user_id = None
    if not current_user.role or current_user.role.name not in {"Super Admin", "Admin", "HR"}:
        scope_user_id = current_user.id
    # Cached 60s per viewer + filters (same TTL as the dashboard
    # summaries). The list is one round trip on a remote database, and
    # it is fetched on nearly every page load (selectors, Users page).
    # Freshness is kept by the reference-data purge: department and
    # user writes purge the "departments" prefix, so an API-driven
    # membership change shows on the very next list call, as before.
    key = (
        f"{scope_user_id or 'all'}:{is_active}:{sort}:{skip}:{limit}"
    )

    async def _load():
        return await department_repo.list_departments_with_member_counts(
            db,
            is_deleted=not is_active,
            sort_desc=(sort == "member_count_desc"),
            skip=skip,
            limit=limit,
            scope_user_id=scope_user_id,
        )

    return await cached_json("departments", key, 60, _load)

@router.get(
    "/{dept_id}",
    response_model=DepartmentResponse,
    responses={404: {"description": "Department not found"}},
)
async def get_department(dept_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, DEPARTMENT_VIEW_PERMISSION)
    await enforce_department_scope(db, current_user, dept_id)
    dept = await department_repo.get_department_by_id(db, dept_id)
    if not dept:
        raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND)
    dept.member_count = await department_repo.count_department_members(db, dept_id)
    return dept

@router.get(
    "/{dept_id}/positions",
    response_model=list[PositionInDepartment],
    responses={404: {"description": "Department not found"}},
)
async def get_department_positions(
    dept_id: UUID,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, gt=0, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    enforce_permission(current_user, DEPARTMENT_VIEW_PERMISSION)
    await enforce_department_scope(db, current_user, dept_id)
    dept = await department_repo.get_department_by_id(db, dept_id)
    if not dept:
        raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND)

    stmt = select(Position).where(Position.department_id == dept_id).offset(skip).limit(limit)
    result = await db.execute(stmt)
    return result.scalars().all()

@router.put(
    "/{dept_id}",
    response_model=DepartmentResponse,
    responses={
        400: {"description": "Department name is already in use"},
        404: {"description": "Department not found"},
        422: {"description": "Invalid department data"},
    },
)
async def update_department(dept_id: UUID, payload: DepartmentUpdate, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, PERM_DEPARTMENT_EDIT)
    await enforce_department_scope(db, current_user, dept_id)
    dept = await department_repo.get_department_by_id(db, dept_id)
    if not dept:
        raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND)

    if payload.name and payload.name != dept.name:
        existing_dept = await department_repo.get_department_by_name(db, payload.name)
        if existing_dept:
            raise HTTPException(status_code=400, detail="This department name is already in use.")

    try:
        update_data = payload.model_dump(exclude_unset=True)
        old_value = {"name": dept.name}
        dept = await department_repo.update_department(
            db, dept, update_data, commit=False
        )
        await log_audit_trail(
            db, current_user.id, "DEPARTMENT_UPDATED", "departments",
            str(dept.id), old_value, {"name": dept.name}, commit=False,
        )
        await db.commit()
        await db.refresh(dept)
        dept.member_count = await department_repo.count_department_members(db, dept_id)
        return dept
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=400, detail="Invalid data provided for department update.")

@router.delete(
    "/{dept_id}",
    responses={404: {"description": "Department not found"}, 400: {"description": "Bad Request"}},
)
async def delete_department(dept_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, "department.delete")
    await enforce_department_scope(db, current_user, dept_id)
    dept = await department_repo.get_department_by_id(db, dept_id)
    if not dept:
        raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND)

    # 🌟 REFACTOR FIX: Using Repo function instead of direct query for better architecture
    has_users = await department_repo.check_users_in_dept(db, dept_id)
    if has_users:
        raise HTTPException(
            status_code=400,
            detail="Cannot delete department. Users are still assigned to this department. Please transfer or remove them first."
        )

    await department_repo.delete_department(db, dept, commit=False)
    await log_audit_trail(
        db, current_user.id, "DEPARTMENT_DELETED", "departments",
        str(dept.id), {"name": dept.name, "is_deleted": False},
        {"name": dept.name, "is_deleted": True}, commit=False,
    )
    await db.commit()
    return {"message": "Department deactivated successfully (Soft Delete)"}

@router.post(
    "/{dept_id}/restore",
    response_model=DepartmentResponse,
    responses={
        400: {"description": "Department is not deleted"},
        404: {"description": "Department not found"},
    },
)
async def restore_department(dept_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, PERM_DEPARTMENT_EDIT)
    await enforce_department_scope(db, current_user, dept_id)
    dept = await department_repo.get_department_any(db, dept_id)
    if not dept:
        raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND)

    if not dept.is_deleted:
        raise HTTPException(status_code=400, detail="Department is not deleted.")

    dept = await department_repo.restore_department(db, dept, commit=False)
    await log_audit_trail(
        db, current_user.id, "DEPARTMENT_RESTORED", "departments",
        str(dept.id), {"name": dept.name, "is_deleted": True},
        {"name": dept.name, "is_deleted": False}, commit=False,
    )
    await db.commit()
    await db.refresh(dept)
    return dept

@router.delete(
    "/{dept_id}/permanent",
    responses={
        404: {"description": "Department not found"},
        500: {"description": "Permanent deletion failed"},
    400: {"description": "Bad Request"}},
)
async def permanent_delete_department(dept_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, "department.delete")
    await enforce_department_scope(db, current_user, dept_id)
    dept = await department_repo.get_department_any(db, dept_id)
    if not dept:
        raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND)

    # 🌟 REFACTOR FIX: Using Repo function instead of direct query
    has_users = await department_repo.check_users_in_dept(db, dept_id)
    if has_users:
        raise HTTPException(
            status_code=400,
            detail="Cannot permanently delete department. Users are still assigned to this department."
        )

    try:
        dept_id_value = dept.id
        dept_name = dept.name
        await department_repo.hard_delete_department(db, dept, commit=False)
        await log_audit_trail(
            db, current_user.id, "DEPARTMENT_PERMANENTLY_DELETED",
            "departments", str(dept_id_value),
            {"name": dept_name}, None, commit=False,
        )
        await db.commit()
        return {"message": "Department permanently deleted successfully (Hard Delete)"}
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=400,
            detail="Cannot permanently delete this department because it is actively linked to existing KPI formulas, settings, or historical reports. Please rely on 'Trash (Soft Delete)' to preserve system history."
        )
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail=str(e))

@router.post(
    "/{dept_id}/users",
    responses={
        400: {"description": "User is already assigned to this department"},
        404: {"description": "Department or user not found"},
        500: {"description": "Database transaction failed"},
    },
)
async def assign_user_to_department(
    dept_id: UUID,
    payload: AssignUserRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, PERM_DEPARTMENT_EDIT)
    await enforce_department_scope(db, current_user, dept_id)
    dept = await department_repo.get_department_by_id(db, dept_id)
    if not dept: raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND)
    await enforce_user_scope(db, current_user, payload.user_id)

    target_user = (await db.execute(select(User).where(User.id == payload.user_id, User.is_deleted == False))).scalars().first()
    if not target_user: raise HTTPException(status_code=404, detail="User not found.")

    existing_assignment = (await db.execute(select(UserDepartment).where(UserDepartment.user_id == payload.user_id, UserDepartment.department_id == dept_id))).scalars().first()
    if existing_assignment:
        raise HTTPException(status_code=400, detail="User is already assigned to this department.")

    try:
        # Employment history + audit in the SAME transaction (KPI
        # timing rule): the as-of resolver must see this assignment.
        old_employment = await _current_employment(db, target_user)
        new_level = normalize_level(payload.user_level) or payload.user_level
        new_assignment = UserDepartment(user_id=payload.user_id, department_id=dept_id, user_level=payload.user_level)
        db.add(new_assignment)
        await permission_repo.purge_user_overrides(db, payload.user_id)
        await record_employment_change(
            db,
            target_user,
            old_employment,
            (
                dept_id,
                dept.name,
                target_user.position_id,
                old_employment[3],
                new_level,
            ),
            current_user,
        )

        # Prevent ghost L0 heads by demoting the previous head
        # (with history + audit, same as the PUT path).
        extra_bump_ids = []
        if new_level == "L0":
            extra_bump_ids = await demote_previous_department_head(
                db, dept, target_user, current_user, None
            )
            dept.head_id = target_user.id
            message = "User successfully assigned as Department Head (L0)."
        else:
            message = f"User successfully assigned to the department at Level {payload.user_level}."

        db.add(dept)
        await db.commit()
        await bump_user_permissions_version(payload.user_id)
        for extra_user_id in extra_bump_ids:
            await bump_user_permissions_version(extra_user_id)
        return {"message": message}
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"Database transaction failed: {str(e)}")

@router.get(
    "/{dept_id}/users",
    responses={404: {"description": "Department not found"}},
)
async def get_department_users(
    dept_id: UUID,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, gt=0, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    enforce_permission(current_user, DEPARTMENT_VIEW_PERMISSION)
    await enforce_department_scope(db, current_user, dept_id)
    dept = await department_repo.get_department_by_id(db, dept_id)
    if not dept: raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND)

    stmt = select(UserDepartment, User).join(User).where(
        UserDepartment.department_id == dept_id,
        User.is_deleted == False
    ).options(
        selectinload(User.position)
    ).order_by(UserDepartment.user_level).offset(skip).limit(limit)

    result = await db.execute(stmt)
    rows = result.all()

    return [{
        "id": user.id,
        "name": f"{user.first_name} {user.last_name}",
        "email": user.email,
        "avatar_url": avatar_url(user.avatar_path, user.avatar_updated_at),
        "initials": avatar_initials(f"{user.first_name} {user.last_name}", user.email),
        "avatar_color_index": avatar_color_index(user.id),
        "position": user.position.name if getattr(user, 'position', None) else "No Title",
        "region_town": user.region_town,
        "user_level": ud.user_level,
        "is_department_head": str(user.id) == str(dept.head_id) if dept.head_id else False
    } for ud, user in rows]

@router.delete(
    "/{dept_id}/users/{user_id}",
    responses={
        404: {"description": "User is not found in this department"},
        500: {"description": "Database transaction failed"},
    },
)
async def remove_user_from_department(dept_id: UUID, user_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    enforce_permission(current_user, PERM_DEPARTMENT_EDIT)
    await enforce_department_scope(db, current_user, dept_id)
    ud = (await db.execute(select(UserDepartment).where(UserDepartment.department_id == dept_id, UserDepartment.user_id == user_id))).scalars().first()
    if not ud: raise HTTPException(status_code=404, detail="User is not found in this department.")

    try:
        dept = await department_repo.get_department_by_id(db, dept_id)
        if dept and str(dept.head_id) == str(user_id):
            dept.head_id = None
            db.add(dept)

        target_user = await db.get(User, user_id)
        if target_user is not None:
            # Employment history + audit in the SAME transaction
            # (KPI timing rule). Old state = the removed membership;
            # new state = any remaining active membership, else no
            # department/level.
            old_position_name = await position_name(db, target_user.position_id)
            remaining = (
                await db.execute(
                    select(UserDepartment).where(
                        UserDepartment.user_id == user_id,
                        UserDepartment.department_id != dept_id,
                        UserDepartment.is_deleted.is_(False),
                    )
                )
            ).scalars().first()
            await permission_repo.purge_user_overrides(db, user_id)
            await record_employment_change(
                db,
                target_user,
                (
                    dept_id,
                    dept.name if dept else None,
                    target_user.position_id,
                    old_position_name,
                    normalize_level(ud.user_level),
                ),
                (
                    remaining.department_id if remaining else None,
                    await department_name(
                        db, remaining.department_id if remaining else None
                    ),
                    target_user.position_id,
                    old_position_name,
                    normalize_level(remaining.user_level) if remaining else None,
                ),
                current_user,
            )

        await db.delete(ud)
        await db.commit()
        await bump_user_permissions_version(user_id)
        return {"message": "User removed from department successfully."}
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"Database transaction failed: {str(e)}")

# ==============================================================================
# 🌟 SUPER ADMIN: Department Process Tracking API
# ==============================================================================
def _process_metric_key(status_enum):
    status_val = status_enum.value if hasattr(status_enum, "value") else str(status_enum)
    if "Draft" in status_val:
        return "DRAFT"
    if "L1" in status_val:
        return "PENDING_L1_REVIEW"
    if "L0" in status_val:
        return "PENDING_L0_REVIEW"
    if "Completed" in status_val or "Approved" in status_val:
        return "COMPLETED"
    if "Rejected" in status_val:
        return "REJECTED"
    return None


async def _get_department_process_metrics(db: AsyncSession, dept_id: UUID):
    metrics_stmt = (
        select(Task.status, func.count(Task.id))
        .join(User, Task.owner_id == User.id)
        .join(UserDepartment, User.id == UserDepartment.user_id)
        .where(
            UserDepartment.department_id == dept_id,
            UserDepartment.is_deleted == False,
            User.is_deleted == False,
            Task.is_deleted == False,
            TaskHistory.is_deleted == False,
        )
        .group_by(Task.status)
    )
    metrics_req = await db.execute(metrics_stmt)
    process_metrics = {
        "DRAFT": 0, "PENDING_L1_REVIEW": 0, "PENDING_L0_REVIEW": 0,
        "COMPLETED": 0, "REJECTED": 0
    }
    for status_enum, count in metrics_req.all():
        metric_key = _process_metric_key(status_enum)
        if metric_key == "COMPLETED":
            process_metrics[metric_key] += count
        elif metric_key:
            process_metrics[metric_key] = count
    return process_metrics


async def _get_recent_department_activities(db: AsyncSession, dept_id: UUID):
    timeline_stmt = (
        select(TaskHistory, Task.title, User.first_name, User.last_name)
        .join(Task, TaskHistory.task_id == Task.id)
        .join(UserDepartment, Task.owner_id == UserDepartment.user_id)
        .outerjoin(User, TaskHistory.changed_by == User.id)
        .where(
            UserDepartment.department_id == dept_id,
            UserDepartment.is_deleted == False,
            User.is_deleted == False,
            Task.is_deleted == False,
            TaskHistory.is_deleted == False,
        )
        .order_by(TaskHistory.created_at.desc())
        .limit(15)
    )
    timeline_req = await db.execute(timeline_stmt)
    return [
        {
            "task_title": task_title,
            "action_by": f"{f_name} {l_name}".strip() if f_name else "System",
            "action": history.action,
            "remarks": history.remarks,
            "timestamp": history.created_at.isoformat()
        }
        for history, task_title, f_name, l_name in timeline_req.all()
    ]


def _progress_bucket(action):
    action_name = str(action).upper()
    if any(value in action_name for value in ("APPROVED", "VERIFIED", "COMPLETED")):
        return "completed"
    if "REJECTED" in action_name:
        return "failed"
    if any(value in action_name for value in ("SUBMITTED", "PENDING", "REVIEW")):
        return "in_progress"
    return "draft"


async def _get_department_progress_trend(db: AsyncSession, dept_id: UUID):
    trend_stmt = (
        select(func.date(TaskHistory.created_at).label("day"), TaskHistory.action, func.count(TaskHistory.id))
        .join(Task, TaskHistory.task_id == Task.id)
        .join(UserDepartment, Task.owner_id == UserDepartment.user_id)
        .join(User, Task.owner_id == User.id)
        .where(
            UserDepartment.department_id == dept_id,
            UserDepartment.is_deleted == False,
            User.is_deleted == False,
            Task.is_deleted == False,
        )
        .group_by(func.date(TaskHistory.created_at), TaskHistory.action)
        .order_by(func.date(TaskHistory.created_at))
    )
    trend_rows = (await db.execute(trend_stmt)).all()
    trend_by_day = {}
    for day, action, count in trend_rows:
        bucket = trend_by_day.setdefault(
            str(day), {"completed": 0, "in_progress": 0, "draft": 0, "failed": 0}
        )
        bucket[_progress_bucket(action)] += int(count)
    return [
        {"label": day, **values}
        for day, values in list(trend_by_day.items())[-30:]
    ]


@router.get(
    "/{dept_id}/process-tracking",
    tags=["Super Admin Tracking"],
    responses={404: {"description": "Department not found"}},
)
async def get_department_process_tracking(
    dept_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    enforce_permission(current_user, DEPARTMENT_VIEW_PERMISSION)
    await enforce_department_scope(db, current_user, dept_id)
    """ဌာနတစ်ခုလုံး၏ Process များ၊ တစ်ဆို့နေမှုများနှင့် Activity Timeline ကို Tracking လိုက်ရန်"""

    # 1. ဌာန ရှိ/မရှိ စစ်ဆေးခြင်း
    dept_check = await db.get(Department, dept_id)
    if not dept_check:
        raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND)

    process_metrics = await _get_department_process_metrics(db, dept_id)
    recent_activities = await _get_recent_department_activities(db, dept_id)
    return {
        "user_name": None, # Department Tracking ဖြစ်၍ User Name ကို Null ထားမည်
        "tracking_metrics": process_metrics,
        "recent_process_activities": recent_activities,
        "progress_trend": await _get_department_progress_trend(db, dept_id),
    }