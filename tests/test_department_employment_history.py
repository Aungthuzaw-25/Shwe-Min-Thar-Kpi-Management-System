"""Departments-router employment mutations must write history + audit.

DB audit finding C2 (2026-12-15): assign/remove mutated membership
without employment-history rows, blinding the as-of KPI resolver.
change_user_level / transfer_user had no callers left (workspace
modals use PUT /users/{id}) and were deleted. Department CRUD
handlers now write audit rows in the same transaction.
"""

import asyncio
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.dependencies import get_current_user
from app.database.base import Base
from app.database.connection import get_db
from app.models.audit_log import AuditLog
from app.models.user_employment_history import UserEmploymentHistory
from app.modules.departments.models import Department, UserDepartment
from app.modules.departments.router import router as departments_router
from app.modules.users.models import (
    Permission,
    Position,
    Role,
    RolePermission,
    User,
    UserPermissionOverride,
)

TABLES = [
    Role.__table__,
    Permission.__table__,
    RolePermission.__table__,
    Department.__table__,
    Position.__table__,
    User.__table__,
    UserDepartment.__table__,
    UserPermissionOverride.__table__,
    UserEmploymentHistory.__table__,
    AuditLog.__table__,
]


async def _setup(tmp_path):
    db_path = tmp_path / "dept-history.db"
    sync_engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(sync_engine, tables=TABLES)
    sync_engine.dispose()
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as db:
        admin_role = Role(name="Super Admin", description="Admin")
        employee_role = Role(name="Department User", description="Employee")
        alpha = Department(name="Alpha", is_deleted=False)
        db.add_all([admin_role, employee_role, alpha])
        await db.flush()
        executive = Position(
            name="Executive", department_id=alpha.id,
            is_active=True, is_deleted=False,
        )
        db.add(executive)
        await db.flush()
        admin = User(
            email="admin@example.com", hashed_password="not-a-real-hash",
            first_name="QA", last_name="Admin", role_id=admin_role.id,
            is_active=True, is_deleted=False,
            user_departments=[
                UserDepartment(department_id=alpha.id, user_level="L0", is_deleted=False)
            ],
        )
        head = User(
            email="head@example.com", hashed_password="not-a-real-hash",
            first_name="QA", last_name="Head", role_id=employee_role.id,
            position_id=executive.id, is_active=True, is_deleted=False,
            user_departments=[
                UserDepartment(department_id=alpha.id, user_level="L0", is_deleted=False)
            ],
        )
        newcomer = User(
            email="new@example.com", hashed_password="not-a-real-hash",
            first_name="QA", last_name="Newcomer", role_id=employee_role.id,
            is_active=True, is_deleted=False,
        )
        permissions = [
            Permission(code=code, description=code)
            for code in (
                "department.create", "department.edit", "department.delete",
                "department.view", "kpi.view",
            )
        ]
        db.add_all([admin, head, newcomer, *permissions])
        await db.flush()
        alpha.head_id = head.id
        db.add(alpha)
        for permission in permissions:
            db.add(RolePermission(role_id=admin_role.id, permission_id=permission.id))
        db.add(
            UserPermissionOverride(
                user_id=newcomer.id,
                permission_id=permissions[-1].id,
                allowed=True,
                scope="ALL",
            )
        )
        await db.commit()
        world = {
            "alpha": alpha, "admin": admin, "head": head, "newcomer": newcomer,
        }

    app = FastAPI()
    app.include_router(departments_router, prefix="/api/v1/departments")

    async def override_db():
        async with factory() as session:
            yield session

    async def override_user():
        async with factory() as session:
            user = (
                await session.execute(
                    select(User)
                    .options(
                        selectinload(User.role),
                        selectinload(User.permission_overrides),
                        selectinload(User.user_departments),
                    )
                    .where(User.id == world["admin"].id)
                )
            ).scalars().first()
            return user

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    return engine, factory, world, app


def _run(tmp_path, scenario):
    async def main():
        engine, factory, world, app = await _setup(tmp_path)
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                await scenario(client, factory, world)
        finally:
            await engine.dispose()

    asyncio.run(main())


async def _history(factory):
    async with factory() as db:
        return (
            await db.execute(
                select(UserEmploymentHistory).order_by(
                    UserEmploymentHistory.created_at
                )
            )
        ).scalars().all()


async def _audits(factory, action=None):
    async with factory() as db:
        stmt = select(AuditLog)
        if action:
            stmt = stmt.where(AuditLog.action == action)
        return (await db.execute(stmt)).scalars().all()


def test_assign_writes_history_audit_and_purges(tmp_path):
    async def scenario(client, factory, world):
        response = await client.post(
            f"/api/v1/departments/{world['alpha'].id}/users",
            json={"user_id": str(world["newcomer"].id), "user_level": "L2"},
        )
        assert response.status_code == 200, response.text

        rows = await _history(factory)
        assert len(rows) == 1
        assert str(rows[0].user_id) == str(world["newcomer"].id)
        assert rows[0].old_department_id is None
        assert rows[0].new_department_name == "Alpha"
        assert rows[0].new_user_level == "L2"

        audits = await _audits(factory, "USER_EMPLOYMENT_CHANGED")
        assert len(audits) == 1
        assert audits[0].new_value["department_name"] == "Alpha"

        async with factory() as db:
            overrides = (
                await db.execute(
                    select(UserPermissionOverride).where(
                        UserPermissionOverride.user_id == world["newcomer"].id
                    )
                )
            ).scalars().all()
        assert overrides == []

    _run(tmp_path, scenario)


def test_assign_at_l0_demotes_head_with_history(tmp_path):
    async def scenario(client, factory, world):
        response = await client.post(
            f"/api/v1/departments/{world['alpha'].id}/users",
            json={"user_id": str(world["newcomer"].id), "user_level": "L0"},
        )
        assert response.status_code == 200, response.text

        async with factory() as db:
            alpha = await db.get(Department, world["alpha"].id)
            assert str(alpha.head_id) == str(world["newcomer"].id)
            head_membership = (
                await db.execute(
                    select(UserDepartment).where(
                        UserDepartment.user_id == world["head"].id
                    )
                )
            ).scalars().first()
            assert head_membership.user_level == "L1"

        rows = await _history(factory)
        by_user = {str(row.user_id): row for row in rows}
        assert by_user[str(world["newcomer"].id)].new_user_level == "L0"
        head_row = by_user[str(world["head"].id)]
        assert head_row.old_user_level == "L0"
        assert head_row.new_user_level == "L1"
        assert "Replaced as department head" in head_row.reason

    _run(tmp_path, scenario)


def test_remove_writes_history_and_audit(tmp_path):
    async def scenario(client, factory, world):
        response = await client.delete(
            f"/api/v1/departments/{world['alpha'].id}/users/{world['head'].id}"
        )
        assert response.status_code == 200, response.text

        async with factory() as db:
            alpha = await db.get(Department, world["alpha"].id)
            assert alpha.head_id is None

        rows = await _history(factory)
        assert len(rows) == 1
        assert str(rows[0].user_id) == str(world["head"].id)
        assert rows[0].old_department_name == "Alpha"
        assert rows[0].old_user_level == "L0"
        assert rows[0].new_department_id is None
        assert rows[0].new_user_level is None

        audits = await _audits(factory, "USER_EMPLOYMENT_CHANGED")
        assert len(audits) == 1

    _run(tmp_path, scenario)


def test_department_crud_writes_audit_rows(tmp_path):
    async def scenario(client, factory, world):
        created = await client.post(
            "/api/v1/departments/", json={"name": "Gamma"}
        )
        assert created.status_code == 201, created.text
        gamma_id = created.json()["id"]

        updated = await client.put(
            f"/api/v1/departments/{gamma_id}", json={"name": "Gamma Prime"}
        )
        assert updated.status_code == 200, updated.text

        deleted = await client.delete(f"/api/v1/departments/{gamma_id}")
        assert deleted.status_code == 200, deleted.text

        restored = await client.post(f"/api/v1/departments/{gamma_id}/restore")
        assert restored.status_code == 200, restored.text

        await client.delete(f"/api/v1/departments/{gamma_id}")
        permanent = await client.delete(
            f"/api/v1/departments/{gamma_id}/permanent"
        )
        assert permanent.status_code == 200, permanent.text

        actions = [row.action for row in await _audits(factory)]
        assert actions == [
            "DEPARTMENT_CREATED",
            "DEPARTMENT_UPDATED",
            "DEPARTMENT_DELETED",
            "DEPARTMENT_RESTORED",
            "DEPARTMENT_DELETED",
            "DEPARTMENT_PERMANENTLY_DELETED",
        ]

    _run(tmp_path, scenario)


def test_level_and_transfer_endpoints_are_gone(tmp_path):
    async def scenario(client, factory, world):
        level = await client.put(
            f"/api/v1/departments/{world['alpha'].id}/users/"
            f"{world['head'].id}/level",
            json={"user_level": "L1"},
        )
        assert level.status_code in (404, 405)

        transfer = await client.put(
            "/api/v1/departments/transfer-user",
            json={
                "user_id": str(world["head"].id),
                "old_department_id": str(world["alpha"].id),
                "new_department_id": str(uuid4()),
            },
        )
        # PUT /{dept_id} catches the literal segment and 422s on
        # UUID parsing — the transfer endpoint itself is gone.
        assert transfer.status_code in (404, 405, 422)

    _run(tmp_path, scenario)
