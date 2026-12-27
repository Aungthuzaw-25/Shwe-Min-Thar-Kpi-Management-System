import hashlib
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import false, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import cached_json
from app.core.dependencies import RoleChecker, enforce_permission, get_current_user
from app.core.timezone import APPLICATION_TIMEZONE  # 🌟 Added for Timezone Conversion
from app.database.connection import get_db
from app.modules.departments.models import Department, UserDepartment
from app.modules.kpi.dashboard_schemas import DashboardSummaryResponse
from app.modules.kpi.dashboard_service import build_dashboard_summary
from app.modules.kpi.executive_intelligence_schemas import (
    ExecutiveEmployeeDetail,
    ExecutiveEmployeePage,
    ExecutiveMonthlyAverageResponse,
    ExecutiveOverview,
)
from app.modules.kpi.executive_intelligence_service import (
    build_executive_overview,
    build_monthly_average_series,
    get_executive_employee_detail,
    list_executive_employee_results,
)
from app.modules.kpi.models import KPIRecord, KPIStatus, PeriodType
from app.modules.kpi.parallel import gather_on_sessions
from app.modules.kpi.period_ranges import normalize_calendar_range
from app.modules.notifications.models import Notification
from app.modules.tasks.models.task import Task, TaskStatus
from app.modules.users.models import Position, User

# Dashboard routes are intentionally untouched by the E2 conversion
# (D3 payload question is still pending), so this module keeps its
# own SA+Admin checker instead of importing it from users.router.
admin_checker = RoleChecker(["Super Admin", "Admin"])


def _dashboard_rate_limit_key(request: Request) -> str:
    """Rate-limit bucket for the expensive dashboard endpoints (F9).

    Per Bearer token when present, else per client IP. The office
    shares one external IP, so a pure-IP key would let one stuck
    client (or retry loop) block the whole office once the bucket
    fills; a token bucket isolates each signed-in user. The token
    itself is never stored — only a truncated hash of it, used as
    the bucket name. Cookie-only callers fall back to the IP.
    """
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        digest = hashlib.sha256(auth[7:].encode()).hexdigest()[:16]
        return f"token:{digest}"
    return get_remote_address(request)


# Module-local limiter (same pattern as the auth router): in-memory,
# per-process, so limits still apply when Redis is down.
limiter = Limiter(key_func=_dashboard_rate_limit_key)

# A dashboard page load calls two of these (summary + overview); a
# human loads at most a few pages a minute. 120/minute per token
# leaves that untouched while a retry loop hammering an uncached
# aggregate hits the wall. Monthly averages (4 stmts) and the
# cached legacy summaries are not limited.
DASHBOARD_READ_LIMIT = "120/minute"

DEPARTMENT_NOT_FOUND_DETAIL = "Department not found."

router = APIRouter()
superadmin_router = APIRouter()
admin_router = APIRouter()
unified_router = APIRouter()
SUPER_ADMIN_ROLE_MARKER = "SUPER ADMIN"


def _normalize_role_name(value: str | None) -> str:
    if not value:
        return ""
    return value.replace("-", " ").replace("_", " ").upper()


def _dashboard_cache_key(
    endpoint: str, user: User, params: dict[str, Any]
) -> str:
    """Cache key for a dashboard aggregate: endpoint + viewer + params.

    The user id is always part of the key, so one user's aggregate can
    never be served to another, even when their scopes look identical.
    The raw role name is included too, so a role change (which the
    write-path purge should already have caught) still misses the old
    entry instead of serving it. Query values render deterministically
    (datetimes via isoformat, enums via value, UUIDs via str) and
    parameter names sort, so the same request always maps to one key.
    """
    role_name = getattr(getattr(user, "role", None), "name", "") or ""
    parts = [endpoint, str(user.id), role_name]
    for name in sorted(params):
        value = params[name]
        if value is None:
            rendered = ""
        elif isinstance(value, datetime):
            rendered = value.isoformat()
        else:
            rendered = str(getattr(value, "value", value))
        parts.append(f"{name}={rendered}")
    return ":".join(parts)


def _completion_percentage(completed_tasks: int, total_tasks: int) -> float:
    """Return completed/total; overdue and late are independent diagnostics."""
    if total_tasks <= 0:
        return 0.0
    return round((completed_tasks / total_tasks) * 100, 2)


@unified_router.get(
    "/summary",
    response_model=DashboardSummaryResponse,
    tags=["Unified Dashboard"],
    responses={400: {"description": "Bad Request"}, 404: {"description": "Not Found"}},
)
@limiter.limit(DASHBOARD_READ_LIMIT)
async def fetch_unified_dashboard_summary(
    request: Request,
    period_type: PeriodType = Query(PeriodType.MONTHLY),
    period_start: datetime | None = Query(None),
    period_end: datetime | None = Query(None),
    department_id: UUID | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return one role-scoped aggregation payload for dashboard consumers.

    Cached 60s per viewer + query (namespace "dashboard", same as the
    other dashboard summaries). The scope computation runs inside the
    cached factory, so a cache hit skips it entirely; a write under
    /api/v1 purges the affected dashboard groups via
    DashboardCacheInvalidationMiddleware (scoped, 2026-11-06 F2),
    and the 60s TTL is the backstop for non-HTTP changes.
    """
    return await cached_json(
        "dashboard",
        _dashboard_cache_key(
            "unified-summary",
            current_user,
            {
                "period_type": period_type,
                "period_start": period_start,
                "period_end": period_end,
                "department_id": department_id,
            },
        ),
        300,
        lambda: _compute_unified_dashboard_summary(
            db, current_user, period_type, period_start, period_end, department_id
        ),
    )


async def _compute_unified_dashboard_summary(
    db: AsyncSession,
    current_user: User,
    period_type: PeriodType,
    period_start: datetime | None,
    period_end: datetime | None,
    department_id: UUID | None,
) -> dict[str, Any]:
    # Route-level batch: the three scope lookups are independent (each
    # needs only the caller's id/role, already in memory), so they run
    # concurrently. The branch conditions are identical to before; only
    # the task list is built conditionally, then unpacked by key.
    scope_user_ids = await _get_scope_user_ids(db, current_user)
    role_name = _normalize_role_name(
        getattr(getattr(current_user, "role", None), "name", None)
    )

    async def _all_user_ids(session: AsyncSession):
        return list(
            (
                await session.execute(
                    select(User.id).where(
                        User.is_deleted.is_(False),
                        User.is_active.is_(True),
                    )
                )
            ).scalars().all()
        )

    async def _membership_department_ids(session: AsyncSession):
        return list(
            (
                await session.execute(
                    select(UserDepartment.department_id)
                    .where(
                        UserDepartment.user_id == current_user.id,
                        UserDepartment.is_deleted.is_(False),
                    )
                    .order_by(UserDepartment.department_id)
                )
            ).scalars().all()
        )

    async def _all_department_ids(session: AsyncSession):
        return list(
            (
                await session.execute(
                    select(Department.id).where(Department.is_deleted.is_(False))
                )
            ).scalars().all()
        )

    keys: list[str] = []
    jobs = []
    if scope_user_ids is None:
        keys.append("users")
        jobs.append(_all_user_ids)
    keys.append("membership")
    jobs.append(_membership_department_ids)
    if SUPER_ADMIN_ROLE_MARKER in role_name or role_name == "HR":
        keys.append("departments")
        jobs.append(_all_department_ids)
    results = dict(zip(keys, await gather_on_sessions(db, jobs)))
    if scope_user_ids is None:
        scope_user_ids = results["users"]
    else:
        scope_user_ids = list(dict.fromkeys(scope_user_ids))
    membership_department_ids = results["membership"]
    if "departments" in results:
        department_ids = results["departments"]
    else:
        department_ids = membership_department_ids

    if department_id is not None:
        scope_user_ids, department_ids = await _apply_department_filter(
            db, department_id, scope_user_ids, department_ids
        )

    try:
        return await build_dashboard_summary(
            db,
            current_user,
            scope_user_ids=list(scope_user_ids),
            department_ids=department_ids,
            period_type=period_type,
            period_start=period_start,
            period_end=period_end,
            department_filtered=department_id is not None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _get_executive_scope(
    db: AsyncSession, current_user: User
) -> tuple[list[UUID] | None, list[UUID] | None, bool]:
    role_name = _normalize_role_name(
        getattr(getattr(current_user, "role", None), "name", None)
    )
    memberships = (
        await db.execute(
            select(UserDepartment.department_id, UserDepartment.user_level)
            .join(Department, Department.id == UserDepartment.department_id)
            .where(
                UserDepartment.user_id == current_user.id,
                UserDepartment.is_deleted.is_(False),
                Department.is_deleted.is_(False),
            )
        )
    ).all()
    levels = {
        str(row.user_level or "")
        .strip()
        .upper()
        .replace("LEVEL ", "L")
        for row in memberships
    }
    if SUPER_ADMIN_ROLE_MARKER in role_name or role_name == "HR":
        visible_departments = None
    else:
        visible_departments = list(
            dict.fromkeys(row.department_id for row in memberships)
        )
    manager_scope = (
        "ADMIN" in role_name
        or role_name == "HR"
        or bool(levels.intersection({"L0", "L1"}))
        or SUPER_ADMIN_ROLE_MARKER in role_name
    )
    scope_user_ids = await _get_scope_user_ids(db, current_user)
    if scope_user_ids is not None:
        if visible_departments:
            members = (
                await db.execute(
                    select(UserDepartment.user_id)
                    .join(User, User.id == UserDepartment.user_id)
                    .where(
                        UserDepartment.department_id.in_(visible_departments),
                        UserDepartment.is_deleted.is_(False),
                        User.is_deleted.is_(False),
                        User.is_active.is_(True),
                    )
                )
            ).scalars().all()
            permitted_members = set(members)
            scope_user_ids = list(
                dict.fromkeys(
                    user_id
                    for user_id in scope_user_ids
                    if user_id in permitted_members
                )
            )
        else:
            scope_user_ids = (
                [current_user.id]
                if current_user.id in scope_user_ids
                else []
            )
    return (
        scope_user_ids,
        visible_departments,
        manager_scope,
    )


async def _apply_department_filter(
    db: AsyncSession,
    department_id: UUID,
    scope_user_ids: list[UUID] | None,
    visible_department_ids: list[UUID] | None,
) -> tuple[list[UUID], list[UUID]]:
    """Narrow an existing authorized scope to one active department."""
    if (
        visible_department_ids is not None
        and department_id not in visible_department_ids
    ):
        raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND_DETAIL)

    active_department_id = await db.scalar(
        select(Department.id).where(
            Department.id == department_id,
            Department.is_deleted.is_(False),
        )
    )
    if active_department_id is None:
        raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND_DETAIL)

    member_query = (
        select(UserDepartment.user_id)
        .join(User, User.id == UserDepartment.user_id)
        .where(
            UserDepartment.department_id == department_id,
            UserDepartment.is_deleted.is_(False),
            User.is_deleted.is_(False),
            User.is_active.is_(True),
        )
    )
    if scope_user_ids is not None:
        member_query = member_query.where(User.id.in_(scope_user_ids))
    member_ids = list(dict.fromkeys((await db.execute(member_query)).scalars().all()))
    return member_ids, [department_id]


@unified_router.get(
    "/executive/overview",
    tags=["Executive KPI Intelligence"],
    responses={
        404: {"description": "Not Found"},
        422: {"description": "Unprocessable Entity"},
    },
)
@limiter.limit(DASHBOARD_READ_LIMIT)
async def fetch_executive_overview(
    request: Request,
    period_id: UUID | None = Query(None),
    period_start: datetime | None = Query(None),
    period_end: datetime | None = Query(None),
    department_id: UUID | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ExecutiveOverview:
    """Return read-only KPI intelligence within the existing dashboard scope."""
    if period_id is not None and (period_start is not None or period_end is not None):
        raise HTTPException(
            status_code=422,
            detail="Use either period_id or a complete period_start/period_end range.",
        )
    if (period_start is None) != (period_end is None):
        raise HTTPException(
            status_code=422,
            detail="period_start and period_end must be provided together.",
        )
    # 422 shape checks above stay outside the cache; scope + build run
    # inside the factory, and build errors propagate uncached.
    return await cached_json(
        "dashboard",
        _dashboard_cache_key(
            "executive-overview",
            current_user,
            {
                "period_id": period_id,
                "period_start": period_start,
                "period_end": period_end,
                "department_id": department_id,
            },
        ),
        300,
        lambda: _compute_executive_overview(
            db, current_user, period_id, period_start, period_end, department_id
        ),
    )


async def _compute_executive_overview(
    db: AsyncSession,
    current_user: User,
    period_id: UUID | None,
    period_start: datetime | None,
    period_end: datetime | None,
    department_id: UUID | None,
) -> dict[str, Any]:
    scope_user_ids, department_ids, show_departments = await _get_executive_scope(
        db, current_user
    )
    if department_id is not None:
        scope_user_ids, department_ids = await _apply_department_filter(
            db, department_id, scope_user_ids, department_ids
        )
    try:
        date_range = (
            normalize_calendar_range(period_start, period_end)
            if period_start is not None and period_end is not None
            else None
        )
        return await build_executive_overview(
            db,
            scope_user_ids=scope_user_ids,
            department_ids=department_ids,
            show_departments=show_departments,
            period_id=period_id,
            period_start=date_range.start_inclusive if date_range else None,
            period_end=date_range.end_exclusive if date_range else None,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@unified_router.get(
    "/executive/monthly-averages",
    tags=["Executive KPI Intelligence"],
    responses={404: {"description": "Not Found"}},
)
async def fetch_executive_monthly_averages(
    year: int = Query(..., ge=1900, le=9998),
    department_id: UUID | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ExecutiveMonthlyAverageResponse:
    """Return authorized department choices and monthly KPI averages.

    Cached 60s per viewer + query (namespace "dashboard"). The
    permission gate above stays outside the cache, so gating never
    depends on cache state; scope + build run inside the factory.
    """
    enforce_permission(current_user, "kpi.view")
    return await cached_json(
        "dashboard",
        _dashboard_cache_key(
            "executive-monthly-averages",
            current_user,
            {"year": year, "department_id": department_id},
        ),
        300,
        lambda: _compute_executive_monthly_averages(
            db, current_user, year, department_id
        ),
    )


async def _compute_executive_monthly_averages(
    db: AsyncSession,
    current_user: User,
    year: int,
    department_id: UUID | None,
) -> dict[str, Any]:
    scope_user_ids, department_ids, _ = await _get_executive_scope(db, current_user)
    visible_departments_query = select(Department.id, Department.name).where(
        Department.is_deleted.is_(False)
    )
    if department_ids is not None:
        visible_departments_query = visible_departments_query.where(
            Department.id.in_(department_ids) if department_ids else false()
        )
    visible_departments = (
        await db.execute(
            visible_departments_query.order_by(Department.name, Department.id)
        )
    ).all()
    visible_department_ids = {row.id for row in visible_departments}
    if department_id is not None and department_id not in visible_department_ids:
        raise HTTPException(status_code=404, detail=DEPARTMENT_NOT_FOUND_DETAIL)

    averages = await build_monthly_average_series(
        db,
        year=year,
        scope_user_ids=scope_user_ids,
        department_ids=[department_id] if department_id is not None else department_ids,
    )
    return ExecutiveMonthlyAverageResponse(
        departments=[
            {"id": row.id, "name": row.name} for row in visible_departments
        ],
        monthly_averages=averages,
    )


@unified_router.get(
    "/executive/employees/{user_id}",
    tags=["Executive KPI Intelligence"],
    responses={404: {"description": "Not Found"}},
)
async def fetch_executive_employee_detail(
    user_id: UUID,
    period_id: UUID = Query(...),
    department_id: UUID | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ExecutiveEmployeeDetail:
    """Return persisted KPI details only for a user in the viewer's dashboard scope."""
    scope_user_ids, department_ids, _ = await _get_executive_scope(db, current_user)
    if department_id is not None:
        scope_user_ids, department_ids = await _apply_department_filter(
            db, department_id, scope_user_ids, department_ids
        )
    detail = await get_executive_employee_detail(
        db,
        user_id=user_id,
        period_id=period_id,
        scope_user_ids=scope_user_ids,
        department_ids=department_ids,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="KPI result not found.")
    return detail


@unified_router.get(
    "/executive/employees",
    tags=["Executive KPI Intelligence"],
    responses={
        404: {"description": "Not Found"},
        422: {"description": "Unprocessable Entity"},
    },
)
async def fetch_executive_employee_results(
    period_id: UUID | None = Query(None),
    period_start: datetime | None = Query(None),
    period_end: datetime | None = Query(None),
    department_id: UUID | None = Query(None),
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ExecutiveEmployeePage:
    """List evaluated employees within the viewer's dashboard scope and time range."""
    if (period_id is None) == (period_start is None and period_end is None):
        raise HTTPException(
            status_code=422,
            detail="Provide either period_id or a complete period_start/period_end range.",
        )
    if (period_start is None) != (period_end is None):
        raise HTTPException(
            status_code=422,
            detail="period_start and period_end must be provided together.",
        )
    scope_user_ids, department_ids, _ = await _get_executive_scope(db, current_user)
    if department_id is not None:
        scope_user_ids, department_ids = await _apply_department_filter(
            db, department_id, scope_user_ids, department_ids
        )
    try:
        date_range = (
            normalize_calendar_range(period_start, period_end)
            if period_start is not None and period_end is not None
            else None
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await list_executive_employee_results(
        db,
        period_id=period_id,
        period_start=date_range.start_inclusive if date_range else None,
        period_end=date_range.end_exclusive if date_range else None,
        scope_user_ids=scope_user_ids,
        department_ids=department_ids,
        offset=offset,
        limit=limit,
    )


async def _get_scope_user_ids(
    db: AsyncSession, current_user: User
) -> list[UUID] | None:
    role_name = _normalize_role_name(getattr(getattr(current_user, "role", None), "name", None))
    if SUPER_ADMIN_ROLE_MARKER in role_name or "SUPERADMIN" in role_name:
        return None

    if "ADMIN" in role_name:
        dept_stmt = select(UserDepartment.department_id).where(
            UserDepartment.user_id == current_user.id,
            UserDepartment.is_deleted.is_(False),
        )
        department_ids = (await db.execute(dept_stmt)).scalars().all()
        if not department_ids:
            return [current_user.id]
        user_stmt = select(UserDepartment.user_id).where(
            UserDepartment.department_id.in_(department_ids),
            UserDepartment.is_deleted.is_(False),
            UserDepartment.user_id.in_(
                select(User.id).where(
                    User.is_deleted.is_(False),
                    User.is_active.is_(True),
                )
            ),
        )
        return (await db.execute(user_stmt)).scalars().all()

    if "LEVEL 0" in role_name or "L0" in role_name or "LEVEL0" in role_name:
        dept_stmt = select(UserDepartment.department_id).where(
            UserDepartment.user_id == current_user.id,
            UserDepartment.is_deleted.is_(False),
        )
        department_ids = (await db.execute(dept_stmt)).scalars().all()
        if not department_ids:
            return [current_user.id]
        user_stmt = select(UserDepartment.user_id).where(
            UserDepartment.department_id.in_(department_ids),
            UserDepartment.is_deleted.is_(False),
            UserDepartment.user_id.in_(
                select(User.id).where(
                    User.is_deleted.is_(False),
                    User.is_active.is_(True),
                )
            ),
        )
        return (await db.execute(user_stmt)).scalars().all()

    if "LEVEL 1" in role_name or "L1" in role_name or "LEVEL1" in role_name:
        dept_stmt = select(UserDepartment.department_id).where(
            UserDepartment.user_id == current_user.id,
            UserDepartment.is_deleted.is_(False),
        )
        department_ids = (await db.execute(dept_stmt)).scalars().all()
        if not department_ids:
            return [current_user.id]
        user_stmt = select(UserDepartment.user_id).where(
            UserDepartment.department_id.in_(department_ids),
            UserDepartment.user_id != current_user.id,
            UserDepartment.is_deleted.is_(False),
            UserDepartment.user_id.in_(
                select(User.id).where(
                    User.is_deleted.is_(False),
                    User.is_active.is_(True),
                )
            ),
        )
        allowed_user_ids = (await db.execute(user_stmt)).scalars().all()
        return list(dict.fromkeys(allowed_user_ids + [current_user.id]))

    # Department User accounts carry their operational level on the active
    # department membership rather than in the coarse role name.
    level_rows = (
        await db.execute(
            select(UserDepartment.user_level).where(
                UserDepartment.user_id == current_user.id,
                UserDepartment.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    normalized_levels = {
        str(level).upper().replace("LEVEL ", "L") for level in level_rows
    }
    if normalized_levels.intersection({"L0", "L1"}):
        department_ids = (
            await db.execute(
                select(UserDepartment.department_id).where(
                    UserDepartment.user_id == current_user.id,
                    UserDepartment.is_deleted.is_(False),
                )
            )
        ).scalars().all()
        user_stmt = select(UserDepartment.user_id).where(
            UserDepartment.department_id.in_(department_ids),
            UserDepartment.is_deleted.is_(False),
            UserDepartment.user_id.in_(
                select(User.id).where(
                    User.is_deleted.is_(False),
                    User.is_active.is_(True),
                )
            ),
        )
        allowed_user_ids = (await db.execute(user_stmt)).scalars().all()
        return list(dict.fromkeys(list(allowed_user_ids) + [current_user.id]))

    return [current_user.id]


_TASK_STATUS_COUNT_LABELS = (
    "total",
    "draft",
    "pending_l1",
    "pending_l0",
    "pending_l1_l0",
    "approved",
    "rejected",
    "completed",
    "pending_all",
    "overdue",
    "late",
)


async def _task_status_counts(
    db: AsyncSession, base_filters: list
) -> dict[str, int]:
    """All task status counts in ONE statement (2026-11-06, F1).

    One ``SELECT count(*) FILTER (...)`` per status instead of one
    query per status (role-scope was 10 queries, process-tracking
    13 — 3 of them the same number computed 3 times: IN_PROGRESS /
    SUBMITTED / PENDING_APPROVAL, and ASSIGNED == DRAFT). The
    duplicates are aliases of one label now. Filter expressions are
    copied verbatim from the old per-status queries, so the numbers
    are identical — only the trip count changes. Same pattern as
    ``_task_diagnostic_statement`` in dashboard_service.py.
    """
    now = datetime.now(UTC)
    stmt = select(
        func.count(Task.id).label("total"),
        func.count(Task.id)
        .filter(Task.status == TaskStatus.DRAFT)
        .label("draft"),
        func.count(Task.id)
        .filter(Task.status == TaskStatus.PENDING_L1)
        .label("pending_l1"),
        func.count(Task.id)
        .filter(Task.status == TaskStatus.PENDING_L0)
        .label("pending_l0"),
        func.count(Task.id)
        .filter(Task.status.in_([TaskStatus.PENDING_L1, TaskStatus.PENDING_L0]))
        .label("pending_l1_l0"),
        func.count(Task.id)
        .filter(Task.status == TaskStatus.APPROVED)
        .label("approved"),
        func.count(Task.id)
        .filter(Task.status == TaskStatus.REJECTED)
        .label("rejected"),
        func.count(Task.id)
        .filter(Task.status == TaskStatus.COMPLETED)
        .label("completed"),
        func.count(Task.id)
        .filter(
            Task.status.in_(
                [TaskStatus.DRAFT, TaskStatus.PENDING_L1, TaskStatus.PENDING_L0]
            )
        )
        .label("pending_all"),
        func.count(Task.id)
        .filter(
            Task.due_date.is_not(None),
            Task.due_date < now,
            Task.status.not_in(
                [TaskStatus.COMPLETED, TaskStatus.APPROVED, TaskStatus.REJECTED]
            ),
        )
        .label("overdue"),
        func.count(Task.id).filter(Task.is_late == True).label("late"),  # noqa: E712
    ).where(*base_filters)
    row = (await db.execute(stmt)).one()
    return {label: int(getattr(row, label) or 0) for label in _TASK_STATUS_COUNT_LABELS}


async def _get_dashboard_task_summary(db: AsyncSession, current_user: User) -> dict[str, Any]:
    scope_user_ids = await _get_scope_user_ids(db, current_user)
    base_filters = [Task.is_deleted == False]
    if scope_user_ids is not None:
        base_filters.append(Task.owner_id.in_(scope_user_ids))

    counts = await _task_status_counts(db, base_filters)
    total_tasks = counts["total"]
    assigned_tasks = counts["draft"]
    in_progress_tasks = counts["pending_l1_l0"]
    submitted_tasks = in_progress_tasks
    pending_approval_tasks = in_progress_tasks
    approved_tasks = counts["approved"]
    rejected_tasks = counts["rejected"]
    completed_tasks = counts["completed"]
    pending_tasks = counts["pending_all"]
    overdue_tasks = counts["overdue"]
    late_tasks = counts["late"]

    if scope_user_ids is not None:
        kpi_stmt = select(func.avg(KPIRecord.percentage)).where(KPIRecord.user_id.in_(scope_user_ids))
    else:
        kpi_stmt = select(func.avg(KPIRecord.percentage))
    kpi_value = (await db.execute(kpi_stmt)).scalar() or 0.0

    summary = {
        "total_tasks": total_tasks,
        "assigned_tasks": assigned_tasks,
        "in_progress_tasks": in_progress_tasks,
        "completed_tasks": completed_tasks,
        "pending_tasks": pending_tasks,
        "submitted_tasks": submitted_tasks,
        "pending_approval_tasks": pending_approval_tasks,
        "approved_tasks": approved_tasks,
        "rejected_tasks": rejected_tasks,
        "overdue_tasks": overdue_tasks,
        "late_tasks": late_tasks,
        "current_kpi_score": round(float(kpi_value), 2),
        # Completion is based only on mutually exclusive lifecycle states.
        # Overdue and late are secondary diagnostics and are not added here.
        "completion_percentage": _completion_percentage(completed_tasks, total_tasks),
    }
    # Backward compatibility with legacy dashboard keys.
    summary.update({
        "completed": completed_tasks,
        "pending": pending_tasks,
        "approved": approved_tasks,
        "rejected": rejected_tasks,
        "assigned": assigned_tasks,
        "in_progress": in_progress_tasks,
        "submitted": submitted_tasks,
        "pending_approval": pending_approval_tasks,
    })
    return summary


@superadmin_router.get("/summary/role-scope", tags=["Dashboard"])
@limiter.limit(DASHBOARD_READ_LIMIT)
async def fetch_dashboard_role_summary(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_checker),
) -> dict[str, Any]:
    """Return a role-scoped summary consistent with the project dashboard data model."""
    summary = await _get_dashboard_task_summary(db, current_user)
    return {"summary": summary}


@superadmin_router.get("/process-tracking", tags=["Dashboard"])
@limiter.limit(DASHBOARD_READ_LIMIT)
async def fetch_process_tracking_summary(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_checker),
) -> dict[str, Any]:
    """Return a zero-safe tracking summary with explicit status and overdue/late counts."""
    scope_user_ids = await _get_scope_user_ids(db, current_user)
    filters = [Task.is_deleted == False]
    if scope_user_ids is not None:
        filters.append(Task.owner_id.in_(scope_user_ids))

    # One statement for all 13 counts (2026-11-06, F1). ASSIGNED is
    # the same number as DRAFT and IN_PROGRESS / SUBMITTED are the
    # same number as PENDING_APPROVAL — they were 3 duplicate queries
    # before; now they are aliases of one label each.
    c = await _task_status_counts(db, filters)
    counts = {
        "TOTAL_TASKS": c["total"],
        "DRAFT": c["draft"],
        "PENDING_L1": c["pending_l1"],
        "PENDING_L0": c["pending_l0"],
        "PENDING_APPROVAL": c["pending_l1_l0"],
        "APPROVED": c["approved"],
        "REJECTED": c["rejected"],
        "COMPLETED": c["completed"],
        "ASSIGNED": c["draft"],
        "IN_PROGRESS": c["pending_l1_l0"],
        "SUBMITTED": c["pending_l1_l0"],
        "OVERDUE": c["overdue"],
        "LATE": c["late"],
    }

    counts.update({
        "Draft": counts["DRAFT"],
        "Pending L1 Approval": counts["PENDING_L1"],
        "Pending L0 Approval": counts["PENDING_L0"],
        "Approved": counts["APPROVED"],
        "Rejected": counts["REJECTED"],
        "Completed": counts["COMPLETED"],
        "Assigned": counts["ASSIGNED"],
        "In Progress": counts["IN_PROGRESS"],
        "Submitted": counts["SUBMITTED"],
        "Pending Approval": counts["PENDING_APPROVAL"],
        "Overdue": counts["OVERDUE"],
        "Late": counts["LATE"],
    })

    return {
        "tracking_metrics": counts,
        "recent_process_activities": [],
        "status": "ok",
    }


async def _get_admin_scope_departments(db: AsyncSession, current_user: User) -> list[str] | None:
    role_name = _normalize_role_name(getattr(getattr(current_user, "role", None), "name", None))
    if SUPER_ADMIN_ROLE_MARKER in role_name:
        return None

    dept_ids = (await db.execute(
        select(UserDepartment.department_id).where(
            UserDepartment.user_id == current_user.id,
            UserDepartment.is_deleted == False,
        )
    )).scalars().all()
    return [str(dept_id) for dept_id in dept_ids] if dept_ids else []


async def _admin_user_counts(
    db: AsyncSession, current_user: User, department_ids: list[str] | None
) -> tuple[int, int]:
    user_filters = [User.is_deleted == False]
    if department_ids is not None and department_ids:
        user_filters.append(User.id.in_(
            select(UserDepartment.user_id).where(
                UserDepartment.department_id.in_(department_ids),
                UserDepartment.is_deleted == False,
            )
        ))
    elif department_ids == []:
        user_filters.append(User.id == current_user.id)
    user_counts = (
        await db.execute(
            select(
                func.count(User.id).label("total_users"),
                func.count(User.id).filter(User.is_active == True).label("active_users"),
            ).where(*user_filters)
        )
    ).one()
    return int(user_counts.total_users or 0), int(user_counts.active_users or 0)


async def _admin_department_count(
    db: AsyncSession, department_ids: list[str] | None
) -> int:
    if department_ids is None:
        return (
            await db.execute(
                select(func.count(Department.id)).where(Department.is_deleted == False)
            )
        ).scalar() or 0
    return len(department_ids)


async def _admin_task_counts(
    db: AsyncSession, current_user: User, department_ids: list[str] | None
):
    task_filters = [Task.is_deleted == False]
    if department_ids:
        task_filters.append(Task.owner_id.in_(
            select(UserDepartment.user_id).where(
                UserDepartment.department_id.in_(department_ids),
                UserDepartment.is_deleted == False,
            )
        ))
    elif department_ids == []:
        task_filters.append(Task.owner_id == current_user.id)
    return (
        await db.execute(
            select(
                func.count(Task.id).label("total_tasks"),
                func.count(Task.id)
                .filter(Task.status.in_([TaskStatus.PENDING_L1, TaskStatus.PENDING_L0]))
                .label("pending_approvals"),
                func.count(Task.id).filter(Task.status == TaskStatus.COMPLETED).label("completed_tasks"),
                func.count(Task.id).filter(Task.status == TaskStatus.APPROVED).label("approved_tasks"),
                func.count(Task.id).filter(Task.status == TaskStatus.REJECTED).label("rejected_tasks"),
                func.count(Task.id)
                .filter(
                    Task.due_date.is_not(None),
                    Task.due_date < datetime.now(UTC),
                    Task.status.not_in(
                        [TaskStatus.COMPLETED, TaskStatus.APPROVED, TaskStatus.REJECTED]
                    ),
                )
                .label("overdue_tasks"),
                func.count(Task.id).filter(Task.is_late == True).label("late_tasks"),
                func.count(Task.id).filter(Task.status == TaskStatus.DRAFT).label("assigned_tasks"),
                func.count(Task.id)
                .filter(
                    Task.status.in_(
                        [TaskStatus.DRAFT, TaskStatus.PENDING_L1, TaskStatus.PENDING_L0]
                    )
                )
                .label("pending_tasks"),
            ).where(*task_filters)
        )
    ).one()


async def _admin_average_kpi(
    db: AsyncSession, current_user: User, department_ids: list[str] | None
):
    kpi_filters = [KPIRecord.percentage.is_not(None), KPIRecord.is_deleted == False]
    if department_ids:
        kpi_filters.append(KPIRecord.department_id.in_(department_ids))
    elif department_ids == []:
        kpi_filters.append(KPIRecord.user_id == current_user.id)
    return (
        await db.execute(select(func.avg(KPIRecord.percentage)).where(*kpi_filters))
    ).scalar() or 0.0


async def _admin_position_count(
    db: AsyncSession, department_ids: list[str] | None
) -> int:
    if department_ids is None:
        return (
            await db.execute(
                select(func.count(Position.id)).where(Position.is_active == True)
            )
        ).scalar() or 0
    if department_ids:
        return (
            await db.execute(
                select(func.count(Position.id)).where(
                    Position.department_id.in_(department_ids),
                    Position.is_active == True,
                )
            )
        ).scalar() or 0
    return 0


async def _admin_users_by_department(
    db: AsyncSession, department_ids: list[str] | None
) -> list[dict[str, Any]]:
    dept_stmt = (
        select(Department.name, func.count(UserDepartment.user_id).label("user_count"))
        .select_from(Department)
        .outerjoin(
            UserDepartment,
            (UserDepartment.department_id == Department.id)
            & (UserDepartment.is_deleted == False)
            & (UserDepartment.user_id.in_(select(User.id).where(User.is_deleted == False))),
        )
        .where(Department.is_deleted == False)
    )
    if department_ids:
        dept_stmt = dept_stmt.where(Department.id.in_(department_ids))
    elif department_ids == []:
        dept_stmt = dept_stmt.where(false())
    dept_stmt = dept_stmt.group_by(Department.name).order_by(
        func.count(UserDepartment.user_id).desc()
    )
    return [
        {"label": name, "value": int(count or 0)}
        for name, count in (await db.execute(dept_stmt)).all()
    ]


async def _admin_kpi_by_department(
    db: AsyncSession, department_ids: list[str] | None
) -> list[dict[str, Any]]:
    dept_kpi_stmt = select(
        Department.name,
        func.avg(KPIRecord.percentage).label("average_kpi")
    ).outerjoin(
        KPIRecord,
        (KPIRecord.department_id == Department.id)
        & (KPIRecord.is_deleted == False)
        & (KPIRecord.percentage.is_not(None)),
    ).where(Department.is_deleted == False)
    if department_ids:
        dept_kpi_stmt = dept_kpi_stmt.where(Department.id.in_(department_ids))
    elif department_ids == []:
        dept_kpi_stmt = dept_kpi_stmt.where(false())
    dept_kpi_stmt = dept_kpi_stmt.group_by(Department.name).order_by(
        func.avg(KPIRecord.percentage).desc()
    )
    return [
        {"label": name, "value": round(float(avg or 0.0), 2)}
        for name, avg in (await db.execute(dept_kpi_stmt)).all()
    ]


@admin_router.get(
    "/summary",
    tags=["Admin Dashboard"],
    responses={403: {"description": "Forbidden"}},
)
async def fetch_admin_dashboard_summary(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_checker),
) -> dict[str, Any]:
    """Admin dashboard summary, cached in Redis for 60s per admin (Batch 2).

    The payload is a department-scoped aggregate; a 60-second freshness
    bound is the trade for not recomputing it on every page load. When
    Redis is not configured the cache helper fails open and the summary
    is computed fresh, exactly as before.
    """
    return await cached_json(
        "dashboard",
        f"admin-summary:{current_user.id}",
        300,
        lambda: _compute_admin_dashboard_summary(db, current_user),
    )


async def _compute_admin_dashboard_summary(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_checker),
) -> dict[str, Any]:
    """Return an admin-scoped summary with actual task, user, KPI, and department data."""
    role_name = _normalize_role_name(getattr(getattr(current_user, "role", None), "name", None))
    if "ADMIN" not in role_name and "SYSTEM ADMIN" not in role_name:
        raise HTTPException(status_code=403, detail="Access Denied. You do not have permission to perform this action.")

    department_ids = await _get_admin_scope_departments(db, current_user)
    # F3 (2026-11-06): the seven builders are independent (each needs
    # only department_ids + the caller, both already in memory), so
    # they run concurrently on separate sessions instead of one wave
    # each. Same statements, same values — only execution order
    # changed. Statement count is unchanged; the wave count drops
    # from ~8 to ~2.
    (
        (total_users, active_users),
        department_count,
        task_counts,
        average_kpi,
        position_count,
        users_by_department,
        kpi_by_department,
    ) = await gather_on_sessions(
        db,
        [
            lambda s: _admin_user_counts(s, current_user, department_ids),
            lambda s: _admin_department_count(s, department_ids),
            lambda s: _admin_task_counts(s, current_user, department_ids),
            lambda s: _admin_average_kpi(s, current_user, department_ids),
            lambda s: _admin_position_count(s, department_ids),
            lambda s: _admin_users_by_department(s, department_ids),
            lambda s: _admin_kpi_by_department(s, department_ids),
        ],
    )
    total_tasks = int(task_counts.total_tasks or 0)
    pending_approvals = int(task_counts.pending_approvals or 0)
    completed_tasks = int(task_counts.completed_tasks or 0)
    rejected_tasks = int(task_counts.rejected_tasks or 0)
    overdue_tasks = int(task_counts.overdue_tasks or 0)
    late_tasks = int(task_counts.late_tasks or 0)

    task_summary = {
        "total": total_tasks,
        "assigned": int(task_counts.assigned_tasks or 0),
        "pending": int(task_counts.pending_tasks or 0),
        "approved": int(task_counts.approved_tasks or 0),
        "completed": completed_tasks,
        "rejected": rejected_tasks,
        "overdue": overdue_tasks,
        "late": late_tasks,
        "completion_percentage": _completion_percentage(completed_tasks, total_tasks),
    }

    # KPIRecord stores an aggregate score for a formula/period, not a
    # per-category result. Task.category is an operational label and cannot be
    # presented as KPI performance. Keep this explicitly unavailable until
    # category-level scoring results exist rather than reporting task counts as
    # performance.
    category_performance = []

    return {
        "metrics": {
            "total_users": total_users,
            "active_users": active_users,
            "departments": department_count,
            "positions": position_count,
            "total_tasks": total_tasks,
            "pending_approvals": pending_approvals,
            "completed_tasks": completed_tasks,
            "overdue_tasks": overdue_tasks,
            "average_kpi": round(float(average_kpi or 0.0), 2),
        },
        "users_by_department": users_by_department,
        "task_summary": task_summary,
        "kpi_by_department": kpi_by_department,
        "category_performance": category_performance,
        "category_performance_status": "unavailable",
        "status": "ok",
    }


@superadmin_router.get("/summary", tags=["Super Admin Dashboard"])
async def fetch_superadmin_dashboard_data(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_checker) # 🌟 ဤနေရာတွင် Token နှင့် Role ကို စစ်ဆေးမည်
) -> dict[str, Any]:
    """Super admin dashboard payload, cached in Redis for 60s (Batch 2).

    The payload is global (it does not vary per super admin), so one
    shared cache entry serves every super admin. Fails open to a fresh
    computation when Redis is unavailable.
    """
    return await cached_json(
        "dashboard",
        "superadmin-summary",
        300,
        lambda: _compute_superadmin_dashboard_data(db, current_user),
    )


async def _compute_superadmin_dashboard_data(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_checker)
) -> dict[str, Any]:
    metrics_stmt = select(
        select(func.count(User.id))
        .where(User.is_deleted.is_(False), User.is_active.is_(True))
        .scalar_subquery()
        .label("total_users"),
        select(func.count(Department.id))
        .where(Department.is_deleted.is_(False))
        .scalar_subquery()
        .label("total_departments"),
        select(func.count(Notification.id))
        .where(
            Notification.is_read.is_(False),
            Notification.is_deleted.is_(False),
        )
        .scalar_subquery()
        .label("active_alerts"),
        select(func.count(KPIRecord.id))
        .where(KPIRecord.is_deleted.is_(False))
        .scalar_subquery()
        .label("total_kpis"),
        select(func.count(KPIRecord.id))
        .where(
            KPIRecord.is_deleted.is_(False),
            KPIRecord.status_bucket.in_([KPIStatus.EXCELLENT, KPIStatus.VERY_GOOD]),
        )
        .scalar_subquery()
        .label("completed_kpis"),
    )
    # F3 (2026-11-06): the four statements are independent, so they
    # run concurrently on separate sessions instead of one wave each.
    # The statements and the row-shaping below are unchanged; only
    # execution order changed. Statement count is unchanged; the wave
    # count drops from 4 to 1.
    async def _metrics_job(session: AsyncSession):
        return (await session.execute(metrics_stmt)).one()

    async def _alerts_job(session: AsyncSession):
        # 🌟 6. Recent Alerts List (BUG & TIMEZONE FIXES)
        recent_alerts_stmt = (
            select(Notification, User)
            .outerjoin(User, Notification.user_id == User.id)
            .where(Notification.is_read.is_(False), Notification.is_deleted.is_(False))
            .order_by(Notification.created_at.desc())
            .limit(6)
        )
        recent_alerts_req = await session.execute(recent_alerts_stmt)
        yangon_tz = APPLICATION_TIMEZONE
        recent_alerts = []
        for n, u in recent_alerts_req.all():
            # 🛡️ Convert Database Naive UTC to Asia/Yangon Local Time
            local_time = n.created_at.replace(tzinfo=UTC).astimezone(yangon_tz)
            # 🛡️ Extract actual user name or fallback to System
            user_name = f"{u.first_name} {u.last_name}" if u else "System Alert"
            recent_alerts.append({
                "name": user_name,
                "title": n.title,
                "message": n.message, # 🛡️ Ensures detailed context is sent to UI
                "time": local_time.strftime("%d %b %Y, %I:%M %p")
            })
        return recent_alerts

    async def _top_depts_job(session: AsyncSession):
        # 7. Top Performing Departments
        top_depts_stmt = (
            select(
                Department.name,
                func.avg(KPIRecord.percentage).label("avg_completion")
            )
            .join(KPIRecord, (Department.id == KPIRecord.department_id) & (KPIRecord.is_deleted == False))
            .where(Department.is_deleted == False)
            .group_by(Department.name)
            .order_by(func.avg(KPIRecord.percentage).desc())
            .limit(5)
        )
        top_depts_req = await session.execute(top_depts_stmt)
        top_departments = []
        for row in top_depts_req.all():
            top_departments.append({
                "name": row[0],
                "completion": round(row[1] or 0.0, 1),
                "avg_score": round(row[1] or 0.0, 2),
                "trend": 0.0
            })
        return top_departments

    async def _trend_job(session: AsyncSession):
        trend_stmt = (
            select(
                func.date(KPIRecord.period_start).label("period"),
                func.avg(KPIRecord.percentage).label("average")
            )
            .where(KPIRecord.period_start.is_not(None), KPIRecord.is_deleted == False)
            .group_by(func.date(KPIRecord.period_start))
            .order_by(func.date(KPIRecord.period_start).desc())
            .limit(7)
        )
        trend_rows = (await session.execute(trend_stmt)).all()
        trend_rows.reverse()
        return {
            "labels": [row.period.strftime("%d %b") if hasattr(row.period, "strftime") else str(row.period) for row in trend_rows],
            "data": [round(float(row.average or 0.0), 2) for row in trend_rows],
        }

    metrics, recent_alerts, top_departments, trend = await gather_on_sessions(
        db, [_metrics_job, _alerts_job, _top_depts_job, _trend_job]
    )
    total_users = metrics.total_users or 0
    total_depts = metrics.total_departments or 0
    active_alerts = metrics.active_alerts or 0
    total_kpis = metrics.total_kpis or 0
    completed_kpis = metrics.completed_kpis or 0

    return {
        "metrics": {
            "total_users": total_users,
            "total_departments": total_depts,
            "total_kpis": total_kpis, 
            "completed_kpis": completed_kpis, 
            "active_alerts": active_alerts
        },
        "recent_alerts": recent_alerts,
        "top_departments": top_departments,
        "trend": trend
    }