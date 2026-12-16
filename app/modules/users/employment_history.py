"""Shared employment-change recording (KPI timing rule).

Every path that mutates department membership / position / level
must write a user_employment_history row + USER_EMPLOYMENT_CHANGED
audit JSON in the SAME transaction as the change, or the as-of KPI
resolver is blind to it. Paths: PUT /users/{id}, user creation at
L0 (head demotion), departments assign/remove.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.models.user_employment_history import UserEmploymentHistory
from app.modules.departments.models import Department, UserDepartment
from app.modules.users import permission_repo
from app.modules.users.models import Position, User
from app.utils.audit import log_audit_trail


def normalize_level(value) -> str | None:
    normalized = str(value or "").strip().upper().replace("LEVEL ", "L")
    return normalized if normalized in {"L0", "L1", "L2"} else None


async def department_name(db: AsyncSession, department_id) -> str | None:
    if department_id is None:
        return None
    department = await db.get(Department, department_id)
    return department.name if department else None


async def position_name(db: AsyncSession, position_id) -> str | None:
    if position_id is None:
        return None
    position = await db.get(Position, position_id)
    return position.name if position else None


async def record_employment_change(
    db: AsyncSession,
    user: User,
    old: tuple,
    new: tuple,
    current_user: User,
    reason: str | None = None,
    effective_from=None,
) -> None:
    """History row + audit old/new JSON, staged in the caller's
    transaction (caller commits). old/new are
    (department_id, department_name, position_id, position_name,
    user_level) tuples."""
    (
        old_department_id,
        old_department_name,
        old_position_id,
        old_position_name,
        old_level,
    ) = old
    (
        new_department_id,
        new_department_name,
        new_position_id,
        new_position_name,
        new_level,
    ) = new
    db.add(
        UserEmploymentHistory(
            user_id=user.id,
            employee_name=f"{user.first_name} {user.last_name}".strip(),
            old_department_id=old_department_id,
            old_department_name=old_department_name,
            new_department_id=new_department_id,
            new_department_name=new_department_name,
            old_position_id=old_position_id,
            old_position_name=old_position_name,
            new_position_id=new_position_id,
            new_position_name=new_position_name,
            old_user_level=old_level,
            new_user_level=new_level,
            reason=reason,
            effective_from=effective_from,
            changed_by_id=current_user.id,
        )
    )
    await log_audit_trail(
        db,
        current_user.id,
        "USER_EMPLOYMENT_CHANGED",
        "users",
        str(user.id),
        {
            "department_id": str(old_department_id) if old_department_id else None,
            "department_name": old_department_name,
            "position_id": str(old_position_id) if old_position_id else None,
            "position_name": old_position_name,
            "user_level": old_level,
        },
        {
            "department_id": str(new_department_id) if new_department_id else None,
            "department_name": new_department_name,
            "position_id": str(new_position_id) if new_position_id else None,
            "position_name": new_position_name,
            "user_level": new_level,
            "reason": reason,
            "effective_from": (
                effective_from.isoformat() if effective_from else None
            ),
        },
        commit=False,
    )


async def demote_previous_department_head(
    db: AsyncSession,
    department: Department,
    new_head: User,
    current_user: User,
    reason: str | None,
    effective_from=None,
) -> list[UUID]:
    """Demote a department's current head to L1 before headship moves
    (no ghost heads). The demotion gets the same history row + audit
    JSON + override purge as any level change. Returns user ids whose
    permissions version must bump after commit. Caller sets head_id.
    """
    previous_head_id = department.head_id
    if previous_head_id is None or str(previous_head_id) == str(new_head.id):
        return []
    previous_membership = (
        await db.execute(
            select(UserDepartment).where(
                UserDepartment.department_id == department.id,
                UserDepartment.user_id == previous_head_id,
                UserDepartment.is_deleted.is_(False),
            )
        )
    ).scalars().first()
    if (
        previous_membership is None
        or normalize_level(previous_membership.user_level) == "L1"
    ):
        return []
    previous_head = await db.get(User, previous_head_id)
    previous_old_level = normalize_level(previous_membership.user_level)
    previous_membership.user_level = "L1"
    db.add(previous_membership)
    await permission_repo.purge_user_overrides(db, previous_head_id)
    if previous_head is not None:
        previous_position_name = await position_name(
            db, previous_head.position_id
        )
        demotion_reason = (
            f"Replaced as department head by "
            f"{new_head.first_name} {new_head.last_name}".strip()
        )
        if reason:
            demotion_reason = f"{demotion_reason}: {reason}"
        await record_employment_change(
            db,
            previous_head,
            (
                department.id,
                department.name,
                previous_head.position_id,
                previous_position_name,
                previous_old_level,
            ),
            (
                department.id,
                department.name,
                previous_head.position_id,
                previous_position_name,
                "L1",
            ),
            current_user,
            reason=demotion_reason,
            effective_from=effective_from,
        )
    return [previous_head_id]