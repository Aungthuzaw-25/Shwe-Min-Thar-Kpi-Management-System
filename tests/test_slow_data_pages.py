"""Slow data pages (2026-11-27): fewer round trips per list call, cached
reference lists, and a truthful health pool reading.

Proven cause (probe on main 3e2814f): on a remote database each SQL
statement costs one RTT, and the Users page fires roles -> departments
-> users SEQUENTIALLY, so ~15 statements x ~480ms RTT ~= 16s. The code
itself is fast (21ms users list on local PG) and has no N+1 — the users
list is a flat 10 statements, so the fix is to cut statements and cache
the reference lists, not to restructure the queries.
"""

import asyncio
import fnmatch
import time
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core import cache as cache_module
from app.core.cache import reference_groups_for_path
from app.core.security import get_password_hash
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.modules.auth import router as auth_router
from app.modules.departments.models import Department, UserDepartment
from app.modules.system.health import _check_db, _get_code_heads
from app.modules.users.models import Role, User

PASSWORD = "StrongPass!123"

SA_ID = UUID("b1111111-1111-1111-1111-111111111111")
ADMIN_ID = UUID("c2222222-2222-2222-2222-222222222222")
EMP_ID = UUID("d3333333-3333-3333-3333-333333333333")
DEPT_A = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
DEPT_B = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")


class FakeRedis:
    """Redis stand-in with faithful SET NX + fnmatch SCAN semantics."""

    def __init__(self):
        self.store = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    async def setex(self, key, ttl, value):
        self.store[key] = value

    async def incr(self, key):
        self.store[key] = int(self.store.get(key, 0)) + 1
        return self.store[key]

    async def delete(self, *keys):
        removed = 0
        for key in keys:
            if self.store.pop(key, None) is not None:
                removed += 1
        return removed

    async def scan_iter(self, match=None, count=None):
        for key in list(self.store):
            if match is None or fnmatch.fnmatch(key, match):
                yield key

    async def ping(self):
        return True


@pytest.fixture()
def world(tmp_path, monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(cache_module, "_client", fake)
    monkeypatch.setattr(cache_module, "_client_unavailable", False)
    auth_router.limiter.enabled = False

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'slowpages.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _init():
        async with engine.begin() as conn:
            await conn.run_sync(lambda c: Base.metadata.create_all(c))
        async with factory() as db:
            sa_role = Role(id=UUID("aa000000-0000-0000-0000-000000000001"), name="Super Admin")
            admin_role = Role(id=UUID("aa000000-0000-0000-0000-000000000002"), name="Admin")
            member_role = Role(id=UUID("aa000000-0000-0000-0000-000000000003"), name="Department User")
            db.add_all([sa_role, admin_role, member_role])
            db.add_all([
                Department(id=DEPT_A, name="Alpha"),
                Department(id=DEPT_B, name="Beta"),
            ])
            await db.flush()
            for uid, email, role in (
                (SA_ID, "sa@example.com", sa_role),
                (ADMIN_ID, "admin@example.com", admin_role),
                (EMP_ID, "emp@example.com", member_role),
            ):
                db.add(User(
                    id=uid, email=email, first_name=email.split("@")[0],
                    last_name="Test", hashed_password=get_password_hash(PASSWORD),
                    local_password_enabled=True, must_change_password=False,
                    is_active=True, role_id=role.id,
                ))
            await db.flush()
            # Memberships so the department selectinload actually fires
            # (with no memberships SQLAlchemy skips it and the count
            # would understate the list's real shape).
            db.add_all([
                UserDepartment(user_id=EMP_ID, department_id=DEPT_A, user_level="L2"),
                UserDepartment(user_id=ADMIN_ID, department_id=DEPT_B, user_level="L2"),
            ])
            await db.commit()

    asyncio.run(_init())

    seen = []

    def _count(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _count)

    async def override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        test_client.fake = fake
        test_client.seen = seen
        test_client.factory = factory
        yield test_client
    app.dependency_overrides.pop(get_db, None)
    event.remove(engine.sync_engine, "before_cursor_execute", _count)
    auth_router.limiter.enabled = True


def _login(client, email):
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _counted(client, method, path, **kwargs):
    client.seen.clear()
    resp = getattr(client, method)(path, **kwargs)
    return resp, list(client.seen)


# ---------------------------------------------------------------------------
# 1. Lean user list — no permission loads
# ---------------------------------------------------------------------------


def test_users_list_has_no_permission_statements(world):
    headers = _login(world, "sa@example.com")
    resp, stmts = _counted(world, "get", "/api/v1/users/?is_active=true", headers=headers)
    assert resp.status_code == 200, resp.text
    assert len(resp.json()) == 3
    # The list itself never reads role permissions or permission
    # overrides (serialize reads role name, position and departments
    # only). The ONE statement allowed to mention them is the auth
    # trip's wide joined load (get_current_user).
    perm_stmts = [
        s for s in stmts
        if "role_permissions" in s or "permission_overrides" in s
    ]
    assert len(perm_stmts) == 1, stmts
    # 1 auth + 1 main + role + user_departments + department
    # + presence (settings + 2 aggregates). Position is skipped:
    # every seeded user has a NULL position_id.
    assert len(stmts) == 8, stmts


def test_deleted_users_list_has_no_permission_statements(world):
    headers = _login(world, "sa@example.com")
    resp, stmts = _counted(world, "get", "/api/v1/users/deleted/list", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == []
    perm_stmts = [
        s for s in stmts
        if "role_permissions" in s or "permission_overrides" in s
    ]
    assert len(perm_stmts) == 1, stmts


# ---------------------------------------------------------------------------
# 2. Roles list — one column query, then cached
# ---------------------------------------------------------------------------


def test_roles_list_column_query_then_cached(world):
    headers = _login(world, "sa@example.com")
    resp, stmts = _counted(world, "get", "/api/v1/users/roles/list", headers=headers)
    assert resp.status_code == 200, resp.text
    assert sorted(r["name"] for r in resp.json()) == ["Admin", "Department User", "Super Admin"]
    # Only the auth trip's wide joined load mentions role_permissions;
    # the roles query itself is a plain column select.
    perm_stmts = [
        s for s in stmts
        if "role_permissions" in s or "permission_overrides" in s
    ]
    assert len(perm_stmts) == 1, stmts
    # 1 auth + 1 column query (id, name) — no Role entity load.
    assert len(stmts) == 2, stmts

    resp2, stmts2 = _counted(world, "get", "/api/v1/users/roles/list", headers=headers)
    assert resp2.status_code == 200, resp2.text
    assert resp2.json() == resp.json()
    # Cache hit: only the auth trip reaches the database.
    assert len(stmts2) == 1, stmts2


# ---------------------------------------------------------------------------
# 3. Departments list — cached, purged on write
# ---------------------------------------------------------------------------


def test_departments_list_cached_then_purged_on_create(world):
    headers = _login(world, "sa@example.com")
    resp, stmts = _counted(world, "get", "/api/v1/departments/", headers=headers)
    assert resp.status_code == 200, resp.text
    assert [d["name"] for d in resp.json()] == ["Alpha", "Beta"]
    assert [d["member_count"] for d in resp.json()] == [1, 1]
    # 1 auth + 1 list query (correlated member-count subquery).
    assert len(stmts) == 2, stmts

    resp2, stmts2 = _counted(world, "get", "/api/v1/departments/", headers=headers)
    assert resp2.status_code == 200, resp2.text
    assert resp2.json() == resp.json()
    # Cache hit: only the auth trip reaches the database.
    assert len(stmts2) == 1, stmts2

    created = world.post("/api/v1/departments/", json={"name": "Gamma"}, headers=headers)
    assert created.status_code == 201, created.text
    # The invalidation middleware purges on a background task; wait
    # for the cached prefix to actually disappear (max 2s).
    deadline = time.time() + 2.0
    while any(k.startswith("kpi:cache:departments:") for k in world.fake.store):
        if time.time() > deadline:
            break
        time.sleep(0.05)
    assert not any(k.startswith("kpi:cache:departments:") for k in world.fake.store)

    resp3, stmts3 = _counted(world, "get", "/api/v1/departments/", headers=headers)
    assert resp3.status_code == 200, resp3.text
    # Gamma has 0 members, so it sorts last (member_count desc).
    assert [d["name"] for d in resp3.json()] == ["Alpha", "Beta", "Gamma"]
    # Recomputed after the purge.
    assert len(stmts3) == 2, stmts3


# ---------------------------------------------------------------------------
# 4. Reference-data purge mapping
# ---------------------------------------------------------------------------


def test_reference_groups_for_path():
    assert reference_groups_for_path("/api/v1/departments/") == ("departments",)
    assert reference_groups_for_path("/api/v1/departments/abc/assign") == ("departments",)
    assert reference_groups_for_path("/api/v1/users/") == ("departments", "roles")
    assert reference_groups_for_path("/api/v1/users/abc") == ("departments", "roles")
    assert reference_groups_for_path("/api/v1/tasks/abc") == ()
    assert reference_groups_for_path("/api/v1/system/health") == ()


# ---------------------------------------------------------------------------
# 5. Health pool snapshot — taken before the fan-out
# ---------------------------------------------------------------------------


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _StubDB:
    async def execute(self, stmt):
        # Report the CURRENT code head so the stub stays valid as
        # migrations land (a hardcoded revision went stale when the
        # employment-history migrations became the new head).
        heads = _get_code_heads() or set()
        return _ScalarResult(next(iter(sorted(heads)), None))

    async def rollback(self):
        return None


def test_check_db_uses_given_pool_snapshot():
    async def _run():
        ok = await _check_db(
            _StubDB(), latency_ms=5,
            pool_snapshot={"checked_out": 2, "size": 10, "checked_out_pct": 20},
        )
        assert ok["status"] == "OK"
        assert ok["details"]["pool"] == {"checked_out": 2, "size": 10, "checked_out_pct": 20}

        full = await _check_db(
            _StubDB(), latency_ms=5,
            pool_snapshot={"checked_out": 10, "size": 10, "checked_out_pct": 100},
        )
        assert full["status"] == "FAIL"
        assert full["message"] == "The database connection pool is full."
        assert full["details"]["pool"]["checked_out_pct"] == 100

    asyncio.run(_run())
