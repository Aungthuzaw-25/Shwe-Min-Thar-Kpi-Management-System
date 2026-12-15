"""User position/department/level change — Backend stage (2026-12-15).

Position validation (exists + not deleted + same department, 422),
old->new capture with history row + audit JSON in the same
transaction, department-change override purge, explicit position
clear, department-change strand guard, and the history read
endpoint.
"""

import asyncio
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.future import select

from app.core.dependencies import get_current_user
from app.database.connection import Base, get_db
from app.models.audit_log import AuditLog
from app.models.system import SystemSetting
from app.models.user_employment_history import UserEmploymentHistory
from app.modules.auth.models import PasswordHistory
from app.modules.departments.models import Department, UserDepartment
from app.modules.tasks.models.activity_timeline import ActivityTimeline
from app.modules.users.models import (
    Permission,
    Position,
    Role,
    RolePermission,
    User,
    UserPermissionOverride,
)
from app.modules.users.router import router

TABLES = [
    Department.__table__,
    UserDepartment.__table__,
    Role.__table__,
    Position.__table__,
    User.__table__,
    Permission.__table__,
    RolePermission.__table__,
    UserPermissionOverride.__table__,
    UserEmploymentHistory.__table__,
    AuditLog.__table__,
    ActivityTimeline.__table__,
    PasswordHistory.__table__,
    SystemSetting.__table__,
]


async def _setup(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'emphist.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync_connection: Base.metadata.create_all(
                sync_connection, tables=TABLES
            )
        )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as db:
        alpha = Department(name="Alpha")
        beta = Department(name="Beta")
        admin_role = Role(name="Super Admin")
        employee_role = Role(name="Department User")
        db.add_all([alpha, beta, admin_role, employee_role])
        await db.flush()

        executive = Position(name="Executive", department_id=alpha.id)
        manager = Position(name="Manager", department_id=alpha.id)
        technician = Position(name="Technician", department_id=beta.id)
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
        employee = User(
            email="emp@example.test",
            hashed_password="not-a-real-hash",
            first_name="QA",
            last_name="Employee",
            role_id=employee_role.id,
            position=executive,
            is_active=True,
            is_deleted=False,
            user_departments=[
                UserDepartment(
                    department_id=alpha.id, user_level="L2", is_deleted=False
                )
            ],
        )
        newcomer = User(
            email="new@example.test",
            hashed_password="not-a-real-hash",
            first_name="QA",
            last_name="Newcomer",
            role_id=employee_role.id,
            is_active=True,
            is_deleted=False,
        )
        head = User(
            email="head@example.test",
            hashed_password="not-a-real-hash",
            first_name="QA",
            last_name="Head",
            role_id=employee_role.id,
            position=manager,
            is_active=True,
            is_deleted=False,
            user_departments=[
                UserDepartment(
                    department_id=alpha.id, user_level="L0", is_deleted=False
                )
            ],
        )
        beta_head = User(
            email="betahead@example.test",
            hashed_password="not-a-real-hash",
            first_name="QA",
            last_name="BetaHead",
            role_id=employee_role.id,
            position=technician,
            is_active=True,
            is_deleted=False,
            user_departments=[
                UserDepartment(
                    department_id=beta.id, user_level="L0", is_deleted=False
                )
            ],
        )
        permission = Permission(code="kpi.view", description="View KPI")
        db.add_all(
            [
                executive,
                manager,
                technician,
                admin,
                employee,
                newcomer,
                head,
                beta_head,
                permission,
            ]
        )
        await db.flush()
        alpha.head_id = head.id
        beta.head_id = beta_head.id
        db.add_all([alpha, beta])
        db.add(
            UserPermissionOverride(
                user_id=employee.id,
                permission_id=permission.id,
                allowed=True,
                scope="ALL",
            )
        )
        db.add(
            UserPermissionOverride(
                user_id=head.id,
                permission_id=permission.id,
                allowed=True,
                scope="ALL",
            )
        )
        await db.commit()
        world = {
            "alpha": alpha,
            "beta": beta,
            "executive": executive,
            "manager": manager,
            "technician": technician,
            "admin": admin,
            "employee": employee,
            "newcomer": newcomer,
            "head": head,
            "beta_head": beta_head,
            "employee_role": employee_role,
        }
        return engine, session_factory, world


async def _client(session_factory, admin):
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(router, prefix="/api/v1/users")

    async def override_db():
        async with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: admin
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _run(tmp_path, scenario):
    async def main():
        engine, factory, world = await _setup(tmp_path)
        try:
            async with await _client(factory, world["admin"]) as client:
                await scenario(client, factory, world)
        finally:
            await engine.dispose()

    asyncio.run(main())


async def _history_rows(factory):
    async with factory() as db:
        return (
            await db.execute(
                select(UserEmploymentHistory).order_by(
                    UserEmploymentHistory.created_at, UserEmploymentHistory.id
                )
            )
        ).scalars().all()


async def _override_count(factory, user_id):
    async with factory() as db:
        rows = (
            await db.execute(
                select(UserPermissionOverride).where(
                    UserPermissionOverride.user_id == user_id
                )
            )
        ).scalars().all()
        return len(rows)


# --- Item 1: position validation --------------------------------------------


def test_cross_department_position_rejected_422(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={"position_id": str(world["technician"].id)},
        )
        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        assert "Technician" in detail and "Beta" in detail and "Alpha" in detail
        assert await _history_rows(factory) == []

    _run(tmp_path, scenario)


def test_bogus_position_id_rejected_422_not_500(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={"position_id": str(uuid4())},
        )
        assert response.status_code == 422, response.text
        assert await _history_rows(factory) == []

    _run(tmp_path, scenario)


def test_deleted_position_rejected_422(tmp_path):
    async def scenario(client, factory, world):
        async with factory() as db:
            manager = await db.get(Position, world["manager"].id)
            manager.is_deleted = True
            await db.commit()
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={"position_id": str(world["manager"].id)},
        )
        assert response.status_code == 422, response.text

    _run(tmp_path, scenario)


def test_position_without_department_rejected_422(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['newcomer'].id}",
            json={"position_id": str(world["executive"].id)},
        )
        assert response.status_code == 422, response.text
        assert "Alpha" in response.json()["detail"]

    _run(tmp_path, scenario)


def test_department_change_stranding_position_rejected(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={"department_id": str(world["beta"].id)},
        )
        assert response.status_code == 422, response.text
        assert "Executive" in response.json()["detail"]
        assert await _history_rows(factory) == []
        assert await _override_count(factory, world["employee"].id) == 1

    _run(tmp_path, scenario)


# --- Items 2-4: capture, history + audit, override purge ---------------------


def test_transfer_records_history_audit_and_purges_overrides(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={
                "department_id": str(world["beta"].id),
                "position_id": str(world["technician"].id),
                "user_level": "L1",
                "reason": "Promotion transfer",
            },
        )
        assert response.status_code == 200, response.text

        rows = await _history_rows(factory)
        assert len(rows) == 1
        row = rows[0]
        assert row.old_department_name == "Alpha"
        assert row.new_department_name == "Beta"
        assert row.old_position_name == "Executive"
        assert row.new_position_name == "Technician"
        assert row.old_user_level == "L2"
        assert row.new_user_level == "L1"
        assert row.reason == "Promotion transfer"
        assert str(row.changed_by_id) == str(world["admin"].id)
        assert row.employee_name == "QA Employee"

        async with factory() as db:
            audits = (
                await db.execute(
                    select(AuditLog).where(
                        AuditLog.action == "USER_EMPLOYMENT_CHANGED"
                    )
                )
            ).scalars().all()
        assert len(audits) == 1
        assert audits[0].old_value["department_name"] == "Alpha"
        assert audits[0].old_value["position_name"] == "Executive"
        assert audits[0].old_value["user_level"] == "L2"
        assert audits[0].new_value["department_name"] == "Beta"
        assert audits[0].new_value["position_name"] == "Technician"
        assert audits[0].new_value["user_level"] == "L1"
        assert audits[0].new_value["reason"] == "Promotion transfer"

        assert await _override_count(factory, world["employee"].id) == 0

    _run(tmp_path, scenario)


def test_level_only_change_records_history(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={"user_level": "L1"},
        )
        assert response.status_code == 200, response.text
        rows = await _history_rows(factory)
        assert len(rows) == 1
        assert rows[0].old_user_level == "L2"
        assert rows[0].new_user_level == "L1"
        assert rows[0].old_department_name == "Alpha"
        assert rows[0].new_department_name == "Alpha"
        assert rows[0].old_position_name == "Executive"
        assert rows[0].new_position_name == "Executive"

    _run(tmp_path, scenario)


def test_no_employment_change_writes_no_history(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={"first_name": "Renamed"},
        )
        assert response.status_code == 200, response.text
        # Same values re-sent: still no history row.
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={
                "department_id": str(world["alpha"].id),
                "position_id": str(world["executive"].id),
                "user_level": "L2",
            },
        )
        assert response.status_code == 200, response.text
        assert await _history_rows(factory) == []
        assert await _override_count(factory, world["employee"].id) == 1

    _run(tmp_path, scenario)


def test_explicit_position_clear_allowed_and_recorded(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={"position_id": None},
        )
        assert response.status_code == 200, response.text
        assert response.json()["position"] is None
        rows = await _history_rows(factory)
        assert len(rows) == 1
        assert rows[0].old_position_name == "Executive"
        assert rows[0].new_position_id is None
        assert rows[0].new_position_name is None

    _run(tmp_path, scenario)


def test_department_change_with_explicit_clear_allowed(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={
                "department_id": str(world["beta"].id),
                "position_id": None,
            },
        )
        assert response.status_code == 200, response.text
        rows = await _history_rows(factory)
        assert len(rows) == 1
        assert rows[0].old_department_name == "Alpha"
        assert rows[0].new_department_name == "Beta"
        assert rows[0].old_position_name == "Executive"
        assert rows[0].new_position_name is None
        assert await _override_count(factory, world["employee"].id) == 0

    _run(tmp_path, scenario)


def test_first_department_assignment_records_history(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['newcomer'].id}",
            json={
                "department_id": str(world["alpha"].id),
                "position_id": str(world["executive"].id),
                "user_level": "L2",
            },
        )
        assert response.status_code == 200, response.text
        rows = await _history_rows(factory)
        assert len(rows) == 1
        assert rows[0].old_department_name is None
        assert rows[0].new_department_name == "Alpha"
        assert rows[0].old_position_name is None
        assert rows[0].new_position_name == "Executive"
        assert rows[0].old_user_level is None
        assert rows[0].new_user_level == "L2"

    _run(tmp_path, scenario)


# --- Item 6: history read endpoint -------------------------------------------


def test_history_endpoint_newest_first_and_shape(tmp_path):
    async def scenario(client, factory, world):
        employee_id = world["employee"].id
        first = await client.put(
            f"/api/v1/users/{employee_id}", json={"user_level": "L1"}
        )
        assert first.status_code == 200, first.text
        second = await client.put(
            f"/api/v1/users/{employee_id}",
            json={
                "department_id": str(world["beta"].id),
                "position_id": str(world["technician"].id),
                "reason": "Transfer",
            },
        )
        assert second.status_code == 200, second.text

        response = await client.get(
            f"/api/v1/users/{employee_id}/employment-history"
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["user_id"] == str(employee_id)
        history = payload["history"]
        assert len(history) == 2
        newest, oldest = history
        assert newest["new_department_name"] == "Beta"
        assert newest["reason"] == "Transfer"
        assert newest["changed_by_name"] == "QA Admin"
        assert newest["created_at"]
        assert oldest["old_user_level"] == "L2"
        assert oldest["new_user_level"] == "L1"

    _run(tmp_path, scenario)


def test_history_endpoint_unknown_user_404(tmp_path):
    async def scenario(client, factory, world):
        response = await client.get(f"/api/v1/users/{uuid4()}/employment-history")
        assert response.status_code == 404, response.text

    _run(tmp_path, scenario)


# --- Session freshness: change reflects on existing session + login ---------
# JWT carries only sub/sid/user_id; get_current_user reloads role,
# permissions, overrides, memberships, position and departments from
# the DB on EVERY request, so an employment change must be visible on
# the employee's very next request with the SAME token — and on a
# fresh login. Proven end-to-end with a real login here.

async def _setup_freshness_world(tmp_path):
    import app.models  # noqa: F401  (full metadata graph for create_all)
    from sqlalchemy import create_engine

    from app.core.security import get_password_hash

    db_path = tmp_path / "freshness.db"
    sync_engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(sync_engine)
    sync_engine.dispose()

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as db:
        alpha = Department(name="Alpha")
        beta = Department(name="Beta")
        admin_role = Role(name="Super Admin")
        employee_role = Role(name="Department User")
        db.add_all([alpha, beta, admin_role, employee_role])
        await db.flush()

        executive = Position(name="Executive", department_id=alpha.id)
        manager = Position(name="Manager", department_id=alpha.id)
        technician = Position(name="Technician", department_id=beta.id)
        admin = User(
            email="admin@example.test",
            hashed_password=get_password_hash("StrongPass!123"),
            first_name="QA",
            last_name="Admin",
            role_id=admin_role.id,
            role=admin_role,
            is_active=True,
            is_deleted=False,
        )
        employee = User(
            email="emp@example.test",
            hashed_password=get_password_hash("StrongPass!123"),
            first_name="QA",
            last_name="Employee",
            role_id=employee_role.id,
            position=executive,
            is_active=True,
            is_deleted=False,
            user_departments=[
                UserDepartment(
                    department_id=alpha.id, user_level="L2", is_deleted=False
                )
            ],
        )
        tasks_create = Permission(code="tasks.create", description="Create tasks")
        tasks_approve = Permission(code="tasks.approve", description="Approve tasks")
        kpi_view = Permission(code="kpi.view", description="View KPI")
        db.add_all(
            [
                executive,
                manager,
                technician,
                admin,
                employee,
                tasks_create,
                tasks_approve,
                kpi_view,
            ]
        )
        await db.flush()
        db.add_all(
            [
                RolePermission(
                    role_id=employee_role.id, permission_id=tasks_create.id
                ),
                RolePermission(
                    role_id=employee_role.id, permission_id=tasks_approve.id
                ),
                # Override-only grant: must disappear when the level
                # change purges overrides.
                UserPermissionOverride(
                    user_id=employee.id,
                    permission_id=kpi_view.id,
                    allowed=True,
                    scope="ALL",
                ),
            ]
        )
        await db.commit()
        world = {
            "alpha": alpha,
            "beta": beta,
            "manager": manager,
            "technician": technician,
            "admin": admin,
            "employee": employee,
        }
        return engine, session_factory, world


def test_employment_change_visible_on_existing_session_and_login(tmp_path):
    async def scenario():
        from fastapi import FastAPI

        from app.modules.auth import router as auth_router_module
        from app.modules.auth.router import router as auth_router

        engine, factory, world = await _setup_freshness_world(tmp_path)
        auth_router_module.limiter.enabled = False
        try:
            # Employee app: real auth (no overrides).
            employee_app = FastAPI()
            employee_app.include_router(auth_router, prefix="/api/v1/auth")

            async def override_db():
                async with factory() as db:
                    yield db

            employee_app.dependency_overrides[get_db] = override_db

            # Admin app: SA override for the PUT (same DB).
            admin_app = FastAPI()
            admin_app.include_router(router, prefix="/api/v1/users")
            admin_app.dependency_overrides[get_db] = override_db
            admin_app.dependency_overrides[get_current_user] = lambda: world["admin"]

            async with AsyncClient(
                transport=ASGITransport(app=employee_app), base_url="http://test"
            ) as employee_client, AsyncClient(
                transport=ASGITransport(app=admin_app), base_url="http://test"
            ) as admin_client:
                login = await employee_client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "emp@example.test",
                        "password": "StrongPass!123",
                    },
                )
                assert login.status_code == 200, login.text
                headers = {
                    "Authorization": f"Bearer {login.json()['access_token']}"
                }

                me = await employee_client.get("/api/v1/auth/me", headers=headers)
                assert me.status_code == 200, me.text
                body = me.json()
                assert body["kpi_level"] == "L2"
                assert body["position_name"] == "Executive"
                assert body["department_name"] == "Alpha"
                assert "tasks.create" in body["permissions"]
                assert "kpi.view" in body["permissions"]  # override grant
                # Level-restricted: L2 cannot review tasks.
                assert "tasks.approve" not in body["permissions"]

                # Promotion: L2 -> L1 + Executive -> Manager.
                put = await admin_client.put(
                    f"/api/v1/users/{world['employee'].id}",
                    json={
                        "position_id": str(world["manager"].id),
                        "user_level": "L1",
                        "reason": "Promotion",
                    },
                )
                assert put.status_code == 200, put.text

                # SAME token, next request: new level/position/permissions.
                me = await employee_client.get("/api/v1/auth/me", headers=headers)
                body = me.json()
                assert body["kpi_level"] == "L1"
                assert body["position_name"] == "Manager"
                assert body["department_name"] == "Alpha"
                assert "tasks.approve" in body["permissions"]
                # Override purged by the level change.
                assert "kpi.view" not in body["permissions"]

                # Transfer: Alpha -> Beta + Manager -> Technician.
                put = await admin_client.put(
                    f"/api/v1/users/{world['employee'].id}",
                    json={
                        "department_id": str(world["beta"].id),
                        "position_id": str(world["technician"].id),
                        "reason": "Transfer",
                    },
                )
                assert put.status_code == 200, put.text

                me = await employee_client.get("/api/v1/auth/me", headers=headers)
                body = me.json()
                assert body["kpi_level"] == "L1"
                assert body["position_name"] == "Technician"
                assert body["department_name"] == "Beta"
                assert "tasks.approve" in body["permissions"]

                # Profile response (admin view) shows the new values too.
                profile = await admin_client.get(
                    f"/api/v1/users/{world['employee'].id}"
                )
                assert profile.status_code == 200, profile.text
                profile_body = profile.json()
                assert profile_body["position"]["name"] == "Technician"
                assert profile_body["departments"][0]["name"] == "Beta"
                assert profile_body["departments"][0]["level"] == "L1"

                # Fresh login sees the same new state.
                relogin = await employee_client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "emp@example.test",
                        "password": "StrongPass!123",
                    },
                )
                assert relogin.status_code == 200, relogin.text
                me = await employee_client.get(
                    "/api/v1/auth/me",
                    headers={
                        "Authorization": f"Bearer {relogin.json()['access_token']}"
                    },
                )
                body = me.json()
                assert body["kpi_level"] == "L1"
                assert body["position_name"] == "Technician"
                assert body["department_name"] == "Beta"
        finally:
            auth_router_module.limiter.enabled = True
            await engine.dispose()

    asyncio.run(scenario())


# --- Department head maintenance on L0 changes ------------------------------
# Old level API semantics: becoming L0 takes headship and demotes the
# previous head to L1; leaving L0 while head clears head_id. The PUT
# path must maintain the same invariant.


async def _department_head(factory, department_id):
    async with factory() as db:
        department = await db.get(Department, department_id)
        return department.head_id


async def _membership_level(factory, user_id):
    async with factory() as db:
        membership = (
            await db.execute(
                select(UserDepartment).where(
                    UserDepartment.user_id == user_id,
                    UserDepartment.is_deleted.is_(False),
                )
            )
        ).scalars().first()
        return membership.user_level if membership else None


def test_promote_to_l0_moves_head_and_demotes_previous(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={"user_level": "L0", "reason": "New head"},
        )
        assert response.status_code == 200, response.text
        assert str(await _department_head(factory, world["alpha"].id)) == str(
            world["employee"].id
        )
        assert await _membership_level(factory, world["head"].id) == "L1"
        assert await _override_count(factory, world["head"].id) == 0

        rows = await _history_rows(factory)
        assert len(rows) == 2
        by_user = {str(row.user_id): row for row in rows}
        employee_row = by_user[str(world["employee"].id)]
        assert employee_row.old_user_level == "L2"
        assert employee_row.new_user_level == "L0"
        head_row = by_user[str(world["head"].id)]
        assert head_row.old_user_level == "L0"
        assert head_row.new_user_level == "L1"
        assert "Replaced as department head" in head_row.reason
        assert "New head" in head_row.reason

    _run(tmp_path, scenario)


def test_demote_head_clears_head_id(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['head'].id}",
            json={"user_level": "L1"},
        )
        assert response.status_code == 200, response.text
        assert await _department_head(factory, world["alpha"].id) is None
        rows = await _history_rows(factory)
        assert len(rows) == 1
        assert rows[0].old_user_level == "L0"
        assert rows[0].new_user_level == "L1"

    _run(tmp_path, scenario)


def test_transfer_l0_into_department_takes_headship(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['head'].id}",
            json={
                "department_id": str(world["beta"].id),
                "position_id": str(world["technician"].id),
                "user_level": "L0",
            },
        )
        assert response.status_code == 200, response.text
        # Transfer out clears the old department's head.
        assert await _department_head(factory, world["alpha"].id) is None
        # Arriving at L0 takes the new department's headship.
        assert str(await _department_head(factory, world["beta"].id)) == str(
            world["head"].id
        )
        assert await _membership_level(factory, world["beta_head"].id) == "L1"

    _run(tmp_path, scenario)


def test_first_assignment_at_l0_takes_headship(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['newcomer'].id}",
            json={
                "department_id": str(world["alpha"].id),
                "position_id": str(world["executive"].id),
                "user_level": "L0",
            },
        )
        assert response.status_code == 200, response.text
        assert str(await _department_head(factory, world["alpha"].id)) == str(
            world["newcomer"].id
        )
        assert await _membership_level(factory, world["head"].id) == "L1"

    _run(tmp_path, scenario)


def test_no_employment_change_leaves_headship_alone(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={"first_name": "Renamed"},
        )
        assert response.status_code == 200, response.text
        assert str(await _department_head(factory, world["alpha"].id)) == str(
            world["head"].id
        )
        assert await _membership_level(factory, world["head"].id) == "L0"
        assert await _history_rows(factory) == []

    _run(tmp_path, scenario)


def test_create_user_at_l0_demotes_previous_head(tmp_path):
    async def scenario(client, factory, world):
        response = await client.post(
            "/api/v1/users/",
            json={
                "first_name": "New",
                "last_name": "Head",
                "email": "newhead@example.com",
                "password": "StrongPass!123",
                "role_id": str(world["employee_role"].id),
                "department_id": str(world["alpha"].id),
                "position_id": str(world["executive"].id),
                "user_level": "L0",
            },
        )
        assert response.status_code == 200, response.text
        new_user_id = response.json()["id"]
        assert str(await _department_head(factory, world["alpha"].id)) == str(
            new_user_id
        )
        assert await _membership_level(factory, world["head"].id) == "L1"
        assert await _override_count(factory, world["head"].id) == 0

        rows = await _history_rows(factory)
        assert len(rows) == 1
        assert str(rows[0].user_id) == str(world["head"].id)
        assert rows[0].old_user_level == "L0"
        assert rows[0].new_user_level == "L1"
        assert "Replaced as department head by New Head" in rows[0].reason

        async with factory() as db:
            audits = (
                await db.execute(
                    select(AuditLog).where(
                        AuditLog.action == "USER_EMPLOYMENT_CHANGED"
                    )
                )
            ).scalars().all()
        assert len(audits) == 1
        assert audits[0].old_value["user_level"] == "L0"
        assert audits[0].new_value["user_level"] == "L1"

    _run(tmp_path, scenario)


def test_create_user_below_l0_leaves_headship_alone(tmp_path):
    async def scenario(client, factory, world):
        response = await client.post(
            "/api/v1/users/",
            json={
                "first_name": "New",
                "last_name": "Staff",
                "email": "newstaff@example.com",
                "password": "StrongPass!123",
                "role_id": str(world["employee_role"].id),
                "department_id": str(world["alpha"].id),
                "position_id": str(world["executive"].id),
                "user_level": "L2",
            },
        )
        assert response.status_code == 200, response.text
        assert str(await _department_head(factory, world["alpha"].id)) == str(
            world["head"].id
        )
        assert await _membership_level(factory, world["head"].id) == "L0"
        assert await _history_rows(factory) == []

    _run(tmp_path, scenario)


def test_put_effective_from_written_live_changes_immediately(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={
                "user_level": "L1",
                "position_id": str(world["manager"].id),
                "effective_from": "2027-01-01",
                "reason": "Pre-entered promotion",
            },
        )
        assert response.status_code == 200, response.text
        # Live membership changes immediately...
        assert await _membership_level(factory, world["employee"].id) == "L1"
        # ...while the history row carries the future effective date
        # for KPI period resolution.
        rows = await _history_rows(factory)
        assert len(rows) == 1
        assert rows[0].effective_from.isoformat() == "2027-01-01"

        history = await client.get(
            f"/api/v1/users/{world['employee'].id}/employment-history"
        )
        assert history.status_code == 200, history.text
        assert history.json()["history"][0]["effective_from"] == "2027-01-01"

    _run(tmp_path, scenario)


def test_head_demotion_row_carries_effective_from(tmp_path):
    async def scenario(client, factory, world):
        response = await client.put(
            f"/api/v1/users/{world['employee'].id}",
            json={"user_level": "L0", "effective_from": "2026-12-01"},
        )
        assert response.status_code == 200, response.text
        rows = await _history_rows(factory)
        by_user = {str(row.user_id): row for row in rows}
        assert by_user[str(world["employee"].id)].effective_from.isoformat() == (
            "2026-12-01"
        )
        assert by_user[str(world["head"].id)].effective_from.isoformat() == (
            "2026-12-01"
        )

    _run(tmp_path, scenario)
