"""Assign-task formula picker: pick the ACTIVE formula first, then categories.

The endpoint returns the assignee's ACTIVE formulas with each formula's
OWN categories (never the merged union ``categories/for-user`` returns),
and task creation validates a submitted ``formula_id`` server-side so the
picker cannot be bypassed. ``categories/for-user`` itself is untouched —
the self-task modal keeps using the union.
"""
import asyncio
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.core.cache as cache_module
from app.core.security import get_password_hash
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.modules.auth import router as auth_router
from app.modules.departments.models import Department, UserDepartment
from app.modules.kpi.category_service import (
    get_eligible_kpi_categories_for_user,
    get_eligible_kpi_formulas_for_user,
)
from app.modules.kpi.models import FormulaStatus, KPIFormula
from app.modules.users.models import (
    Permission,
    Position,
    Role,
    RolePermission,
    User,
)


class FakeRedis:
    """Minimal in-memory cache stand-in (same shape as the perf tests')."""

    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None, nx=False):
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)

    def scan_iter(self, match=None):
        import fnmatch

        for key in list(self.store):
            if match is None or fnmatch.fnmatch(key, match):
                yield key

PASSWORD = "StrongPass!123"

SA_ROLE_ID = UUID("aa000001-0000-0000-0000-000000000001")
DU_ROLE_ID = UUID("aa000002-0000-0000-0000-000000000001")
ADMIN_ROLE_ID = UUID("aa000008-0000-0000-0000-000000000001")
DEPT_A_ID = UUID("aa000003-0000-0000-0000-000000000001")
DEPT_B_ID = UUID("aa000004-0000-0000-0000-000000000001")
POS_EXEC_ID = UUID("aa000005-0000-0000-0000-000000000001")
POS_OTHER_ID = UUID("aa000006-0000-0000-0000-000000000001")
POS_THIRD_ID = UUID("aa000007-0000-0000-0000-000000000001")

L0_DU_ID = UUID("b0000001-0000-0000-0000-000000000001")
L0_SA_ID = UUID("b0000002-0000-0000-0000-000000000001")
L1_ID = UUID("b0000003-0000-0000-0000-000000000001")
L2_ID = UUID("b0000004-0000-0000-0000-000000000001")
SA_L2_ID = UUID("b0000005-0000-0000-0000-000000000001")
EMP_ID = UUID("b0000006-0000-0000-0000-000000000001")
EMP_OTHER_ID = UUID("b0000007-0000-0000-0000-000000000001")
EMP_FALLBACK_ID = UUID("b0000008-0000-0000-0000-000000000001")
EMP_L1_ID = UUID("b0000009-0000-0000-0000-000000000001")
EMP_B_ID = UUID("b000000a-0000-0000-0000-000000000001")
INACTIVE_ID = UUID("b000000b-0000-0000-0000-000000000001")
SA_L1_ID = UUID("b000000c-0000-0000-0000-000000000001")
ADMIN_ID = UUID("b000000d-0000-0000-0000-000000000001")

FORMULA_A_ID = UUID("c0000001-0000-0000-0000-000000000001")
FORMULA_B_ID = UUID("c0000002-0000-0000-0000-000000000001")
FORMULA_C_ID = UUID("c0000003-0000-0000-0000-000000000001")
FORMULA_D_ID = UUID("c0000004-0000-0000-0000-000000000001")
FORMULA_E_ID = UUID("c0000005-0000-0000-0000-000000000001")
FORMULA_F_ID = UUID("c0000006-0000-0000-0000-000000000001")
FORMULA_G_ID = UUID("c0000007-0000-0000-0000-000000000001")


def _formula(formula_id, *, name, dept, level, position_id, categories,
             month, version=1, status=FormulaStatus.ACTIVE, is_active=True):
    return KPIFormula(
        id=formula_id, name=name, department_id=dept, user_level=level,
        position_id=position_id,
        position_name=None,
        categories=[{"name": c} for c in categories],
        is_active=is_active, status=status, version=version,
        effective_month=month, is_deleted=False,
    )


def _user(user_id, email, role_id, position_id):
    return User(
        id=user_id, email=email, first_name="t", last_name="T",
        hashed_password=get_password_hash(PASSWORD),
        local_password_enabled=True, must_change_password=False,
        is_active=True, role_id=role_id, position_id=position_id,
    )


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """TestClient world: departments, levels, positions, users, formulas."""
    fake_redis = FakeRedis()
    cache_module._client = fake_redis
    cache_module._client_unavailable = False
    auth_router.limiter.enabled = False
    db_path = tmp_path_factory.mktemp("db") / "world.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _seed():
        async with engine.begin() as conn:
            await conn.run_sync(lambda c: Base.metadata.create_all(c))
        async with factory() as db:
            db.add(Role(id=SA_ROLE_ID, name="Super Admin"))
            db.add(Role(id=DU_ROLE_ID, name="Department User"))
            db.add(Role(id=ADMIN_ROLE_ID, name="Admin"))
            # bulk-create gates on tasks.create before the creator check;
            # grant it to the non-SA roles (SA bypasses permission checks).
            tasks_create = Permission(code="tasks.create", description="Create tasks")
            db.add(tasks_create)
            await db.flush()
            db.add(RolePermission(role_id=DU_ROLE_ID, permission_id=tasks_create.id))
            db.add(RolePermission(role_id=ADMIN_ROLE_ID, permission_id=tasks_create.id))
            db.add(Department(id=DEPT_A_ID, name="Alpha"))
            db.add(Department(id=DEPT_B_ID, name="Beta"))
            db.add(Position(id=POS_EXEC_ID, name="Sales Executive", department_id=DEPT_A_ID, is_active=True, is_deleted=False))
            db.add(Position(id=POS_OTHER_ID, name="Warehouse Staff", department_id=DEPT_A_ID, is_active=True, is_deleted=False))
            db.add(Position(id=POS_THIRD_ID, name="Field Officer", department_id=DEPT_A_ID, is_active=True, is_deleted=False))
            await db.flush()
            users = [
                (_user(L0_DU_ID, "l0du@example.com", DU_ROLE_ID, POS_EXEC_ID), DEPT_A_ID, "L0"),
                (_user(L0_SA_ID, "l0sa@example.com", SA_ROLE_ID, POS_EXEC_ID), DEPT_A_ID, "L0"),
                (_user(L1_ID, "l1@example.com", DU_ROLE_ID, POS_EXEC_ID), DEPT_A_ID, "L1"),
                (_user(L2_ID, "l2@example.com", DU_ROLE_ID, POS_EXEC_ID), DEPT_A_ID, "L2"),
                (_user(SA_L2_ID, "sal2@example.com", SA_ROLE_ID, POS_EXEC_ID), DEPT_A_ID, "L2"),
                (_user(EMP_ID, "emp@example.com", DU_ROLE_ID, POS_EXEC_ID), DEPT_A_ID, "L2"),
                (_user(EMP_OTHER_ID, "empother@example.com", DU_ROLE_ID, POS_OTHER_ID), DEPT_A_ID, "L2"),
                (_user(EMP_FALLBACK_ID, "empfb@example.com", DU_ROLE_ID, POS_THIRD_ID), DEPT_A_ID, "L2"),
                (_user(EMP_L1_ID, "empl1@example.com", DU_ROLE_ID, POS_EXEC_ID), DEPT_A_ID, "L1"),
                (_user(EMP_B_ID, "empb@example.com", DU_ROLE_ID, POS_EXEC_ID), DEPT_B_ID, "L2"),
                (_user(SA_L1_ID, "sal1@example.com", SA_ROLE_ID, POS_EXEC_ID), DEPT_A_ID, "L1"),
                (_user(ADMIN_ID, "admin@example.com", ADMIN_ROLE_ID, POS_EXEC_ID), DEPT_A_ID, "L0"),
            ]
            for user, dept_id, level in users:
                db.add(user)
                db.add(UserDepartment(user_id=user.id, department_id=dept_id,
                                      user_level=level, is_deleted=False))
            inactive = _user(INACTIVE_ID, "gone@example.com", DU_ROLE_ID, POS_EXEC_ID)
            inactive.is_active = False
            db.add(inactive)
            db.add(UserDepartment(user_id=INACTIVE_ID, department_id=DEPT_A_ID,
                                  user_level="L2", is_deleted=False))
            db.add(_formula(FORMULA_A_ID, name="Sales 2026", dept=DEPT_A_ID,
                            level="L2", position_id=POS_EXEC_ID,
                            categories=["Sales", "Quality"], month="2026-11", version=1))
            db.add(_formula(FORMULA_B_ID, name="Sales 2027", dept=DEPT_A_ID,
                            level="L2", position_id=POS_EXEC_ID,
                            categories=["Support"], month="2026-12", version=2))
            db.add(_formula(FORMULA_C_ID, name="Draft formula", dept=DEPT_A_ID,
                            level="L2", position_id=POS_EXEC_ID,
                            categories=["Legacy"], month="2026-10",
                            status=FormulaStatus.DRAFT))
            db.add(_formula(FORMULA_D_ID, name="General fallback", dept=DEPT_A_ID,
                            level="L2", position_id=None,
                            categories=["General"], month="2026-09"))
            db.add(_formula(FORMULA_E_ID, name="Warehouse 2026", dept=DEPT_A_ID,
                            level="L2", position_id=POS_OTHER_ID,
                            categories=["Warehouse"], month="2026-12"))
            db.add(_formula(FORMULA_F_ID, name="Beta formula", dept=DEPT_B_ID,
                            level="L2", position_id=POS_EXEC_ID,
                            categories=["BetaOnly"], month="2026-12"))
            # L0 formula so an SA's OWN task has an eligible category.
            db.add(_formula(FORMULA_G_ID, name="Management 2026", dept=DEPT_A_ID,
                            level="L0", position_id=POS_EXEC_ID,
                            categories=["Management"], month="2026-12"))
            await db.commit()

    asyncio.run(_seed())

    async def override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app, raise_server_exceptions=False) as client:
        client._db_factory = factory
        yield client
    app.dependency_overrides.pop(get_db, None)
    auth_router.limiter.enabled = True


def _login(world, email):
    resp = world.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _list(world, actor_email, user_id):
    return world.get(f"/api/v1/tasks/formulas/for-user/{user_id}",
                     headers=_login(world, actor_email))


def _create(world, actor_email, *, category, owner_id=None, formula_id=None):
    payload = {
        "title": "Assigned KPI task",
        "category": category,
        "due_date": "2026-12-20T00:00:00",
        "grace_period_days": 0,
    }
    if owner_id is not None:
        payload["owner_id"] = str(owner_id)
    if formula_id is not None:
        payload["formula_id"] = str(formula_id)
    return world.post("/api/v1/tasks", json=payload,
                      headers=_login(world, actor_email))


# --- endpoint: per-formula split -------------------------------------------

def test_endpoint_lists_each_formulas_own_categories_newest_first(world):
    resp = _list(world, "l0du@example.com", EMP_ID)
    assert resp.status_code == 200, resp.text
    formulas = resp.json()["formulas"]
    assert [f["formula_id"] for f in formulas] == [str(FORMULA_B_ID), str(FORMULA_A_ID)]
    by_id = {f["formula_id"]: f for f in formulas}
    assert by_id[str(FORMULA_B_ID)]["categories"] == ["Support"]
    assert by_id[str(FORMULA_B_ID)]["name"] == "Sales 2027"
    assert by_id[str(FORMULA_B_ID)]["version"] == 2
    assert by_id[str(FORMULA_B_ID)]["effective_month"] == "2026-12"
    assert by_id[str(FORMULA_A_ID)]["categories"] == ["Quality", "Sales"]
    # No cross-mixing: neither formula carries the other's categories,
    # and the draft / fallback / other-position / other-department
    # formulas never appear.
    assert {c for f in formulas for c in f["categories"]} == {"Sales", "Quality", "Support"}


def test_endpoint_single_formula(world):
    resp = _list(world, "l0du@example.com", EMP_OTHER_ID)
    assert resp.status_code == 200, resp.text
    formulas = resp.json()["formulas"]
    assert len(formulas) == 1
    assert formulas[0]["formula_id"] == str(FORMULA_E_ID)
    assert formulas[0]["categories"] == ["Warehouse"]


def test_endpoint_no_position_match_falls_back(world):
    resp = _list(world, "l0du@example.com", EMP_FALLBACK_ID)
    assert resp.status_code == 200, resp.text
    formulas = resp.json()["formulas"]
    assert len(formulas) == 1
    assert formulas[0]["formula_id"] == str(FORMULA_D_ID)
    assert formulas[0]["categories"] == ["General"]


def test_endpoint_no_formula_returns_empty_list(world):
    resp = _list(world, "l0du@example.com", EMP_L1_ID)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"formulas": []}


# --- endpoint: hierarchy gates (same as categories/for-user) ---------------

def test_endpoint_cross_department_403(world):
    assert _list(world, "l0du@example.com", EMP_B_ID).status_code == 403


def test_endpoint_l1_to_l0_403(world):
    assert _list(world, "l1@example.com", L0_DU_ID).status_code == 403


def test_endpoint_l2_to_l2_403(world):
    assert _list(world, "l2@example.com", EMP_ID).status_code == 403


def test_endpoint_sa_bypasses_hierarchy(world):
    # Super Admin (GLOBAL_SCOPE_ROLES) with an L2 membership may still
    # list for an L2 assignee in the same department.
    resp = _list(world, "sal2@example.com", EMP_ID)
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["formulas"]) == 2


def test_endpoint_unknown_assignee_404(world):
    assert _list(world, "l0du@example.com", uuid4()).status_code == 404


def test_endpoint_inactive_assignee_404(world):
    assert _list(world, "l0du@example.com", INACTIVE_ID).status_code == 404


# --- service: refactor keeps the union unchanged ---------------------------

def test_service_formulas_and_union(world):
    """Refactor pin: the formula list drives the union; the union itself
    (what categories/for-user and the self-task modal use) is unchanged."""
    async def _check():
        async with world._db_factory() as db:
            formulas = await get_eligible_kpi_formulas_for_user(db, EMP_ID)
            assert {f.id for f in formulas} == {FORMULA_A_ID, FORMULA_B_ID}
            categories = await get_eligible_kpi_categories_for_user(db, EMP_ID)
            assert categories == {"Sales", "Quality", "Support"}

    asyncio.run(_check())


# --- creation: server-side formula validation ------------------------------

def test_create_with_matching_formula_accepted(world):
    resp = _create(world, "l0du@example.com", category="Sales",
                   owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 200, resp.text
    assert resp.json()["category"] == "Sales"
    assert resp.json()["owner_id"] == str(EMP_ID)


def test_create_category_from_other_formula_rejected(world):
    resp = _create(world, "l0du@example.com", category="Support",
                   owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 403, resp.text
    assert "does not belong to the chosen formula" in resp.json()["detail"]


def test_create_category_from_other_formula_rejected_reverse(world):
    resp = _create(world, "l0du@example.com", category="Sales",
                   owner_id=EMP_ID, formula_id=FORMULA_B_ID)
    assert resp.status_code == 403, resp.text


def test_create_unknown_formula_404(world):
    resp = _create(world, "l0du@example.com", category="Sales",
                   owner_id=EMP_ID, formula_id=uuid4())
    assert resp.status_code == 404, resp.text


def test_create_formula_of_other_department_rejected(world):
    resp = _create(world, "l0du@example.com", category="BetaOnly",
                   owner_id=EMP_ID, formula_id=FORMULA_F_ID)
    assert resp.status_code == 403, resp.text
    assert "not available for the chosen assignee" in resp.json()["detail"]


def test_create_without_formula_id_unchanged(world):
    # Backward compatible: no formula_id keeps the old merged-set check.
    resp = _create(world, "l0du@example.com", category="Support", owner_id=EMP_ID)
    assert resp.status_code == 200, resp.text


def test_create_without_formula_id_unknown_category_403(world):
    resp = _create(world, "l0du@example.com", category="Nope", owner_id=EMP_ID)
    assert resp.status_code == 403, resp.text


# --- single-create: SA out of assignment, own task stays ------------------

def test_create_sa_l0_assigning_forbidden(world):
    resp = _create(world, "l0sa@example.com", category="Sales",
                   owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 403, resp.text
    assert "Super Admins cannot assign tasks" in resp.json()["detail"]


def test_create_sa_l1_assigning_forbidden(world):
    resp = _create(world, "sal1@example.com", category="Sales",
                   owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 403, resp.text
    assert "Super Admins cannot assign tasks" in resp.json()["detail"]


def test_create_sa_own_task_still_works(world):
    resp = _create(world, "l0sa@example.com", category="Management")
    assert resp.status_code == 200, resp.text
    assert resp.json()["owner_id"] == str(L0_SA_ID)


def test_create_sa_own_task_explicit_owner_still_works(world):
    resp = _create(world, "l0sa@example.com", category="Management",
                   owner_id=L0_SA_ID)
    assert resp.status_code == 200, resp.text
    assert resp.json()["owner_id"] == str(L0_SA_ID)


def test_create_l1_manager_assigning_still_works(world):
    resp = _create(world, "l1@example.com", category="Sales",
                   owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 200, resp.text
    assert resp.json()["owner_id"] == str(EMP_ID)


def test_create_admin_assigning_still_works(world):
    resp = _create(world, "admin@example.com", category="Sales",
                   owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 200, resp.text
    assert resp.json()["owner_id"] == str(EMP_ID)


# --- bulk-create: the Assign modal's path ----------------------------------

def _bulk_create(world, actor_email, *, category, owner_id, formula_id=None):
    payload = {
        "category": category,
        "tasks": [{
            "title": "Bulk assigned KPI task",
            "owner_id": str(owner_id),
            "due_date": "2026-12-20T00:00:00",
            "grace_period_days": 0,
        }],
    }
    if formula_id is not None:
        payload["formula_id"] = str(formula_id)
    return world.post("/api/v1/tasks/bulk-create", json=payload,
                      headers=_login(world, actor_email))


# --- SA out of task assignment (Zenn, 2026-12-02) --------------------------
# Super Admins get an explicit 403 on bulk-create, even with L0/L1
# department membership. The formula-validation scenarios below now run
# with a normal L0 assigner so the modal path stays covered; Admin and
# L0/L1 managers assign exactly as before.

def test_bulk_create_sa_l0_assigner_forbidden(world):
    resp = _bulk_create(world, "l0sa@example.com", category="Sales",
                        owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 403, resp.text
    assert "Super Admins cannot assign tasks" in resp.json()["detail"]


def test_bulk_create_sa_l1_assigner_forbidden(world):
    resp = _bulk_create(world, "sal1@example.com", category="Sales",
                        owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 403, resp.text
    assert "Super Admins cannot assign tasks" in resp.json()["detail"]


def test_bulk_create_sa_without_formula_id_forbidden(world):
    resp = _bulk_create(world, "l0sa@example.com", category="Support", owner_id=EMP_ID)
    assert resp.status_code == 403, resp.text
    assert "Super Admins cannot assign tasks" in resp.json()["detail"]


def test_bulk_create_admin_assigner_still_works(world):
    resp = _bulk_create(world, "admin@example.com", category="Sales",
                        owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 201, resp.text
    assert resp.json()[0]["owner_id"] == str(EMP_ID)


def test_bulk_create_l1_manager_assigner_still_works(world):
    resp = _bulk_create(world, "l1@example.com", category="Sales",
                        owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 201, resp.text
    assert resp.json()[0]["owner_id"] == str(EMP_ID)


def test_bulk_create_with_matching_formula_accepted(world):
    resp = _bulk_create(world, "l0du@example.com", category="Sales",
                        owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 201, resp.text
    assert len(resp.json()) == 1
    assert resp.json()[0]["category"] == "Sales"
    assert resp.json()[0]["owner_id"] == str(EMP_ID)


def test_bulk_create_category_from_other_formula_rejected(world):
    resp = _bulk_create(world, "l0du@example.com", category="Support",
                        owner_id=EMP_ID, formula_id=FORMULA_A_ID)
    assert resp.status_code == 403, resp.text
    assert "does not belong to the chosen formula" in resp.json()["detail"]


def test_bulk_create_without_formula_id_unchanged(world):
    # Backward compatible: no formula_id keeps the old merged-set check.
    resp = _bulk_create(world, "l0du@example.com", category="Support", owner_id=EMP_ID)
    assert resp.status_code == 201, resp.text


def test_bulk_create_without_formula_id_unknown_category_403(world):
    resp = _bulk_create(world, "l0du@example.com", category="Nope", owner_id=EMP_ID)
    assert resp.status_code == 403, resp.text
