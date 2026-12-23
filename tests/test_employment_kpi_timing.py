"""Employment KPI timing rule (Zenn, 2026-12-15).

A mid-period promotion/transfer must NOT change the current
period's KPI: formula resolution reads employment AS OF the period
start from user_employment_history. Promoted Nov 15 -> November
resolves the OLD formula, December the NEW one. Effective Nov 1 ->
November already uses NEW. Backdated effective_from wins over the
recording date. Joined mid-period -> live employment.
"""

import asyncio
from datetime import date, datetime
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.database.base import Base
from app.models.user_employment_history import UserEmploymentHistory
from app.modules.departments.models import Department, UserDepartment
from app.modules.kpi import engine as engine_module
from app.modules.kpi.engine import KPICalculationEngine
from app.modules.kpi.models import (
    FormulaStatus,
    KPIAssignment,
    KPIFormula,
    KPIFormulaPeriod,
    KPILevelSetting,
    KPIPeriod,
    KPIPeriodStatus,
    KPIScoringRuleItem,
    PeriodType,
)
from app.modules.users.models import Position, Role, User

TABLES = [
    Role.__table__,
    Department.__table__,
    Position.__table__,
    User.__table__,
    UserDepartment.__table__,
    KPIFormula.__table__,
    KPIFormulaPeriod.__table__,
    KPIPeriod.__table__,
    KPIAssignment.__table__,
    KPILevelSetting.__table__,
    KPIScoringRuleItem.__table__,
    UserEmploymentHistory.__table__,
]

# Period starts stored naive-UTC; Yangon Nov 1 00:00 = Oct 31 17:30 UTC.
NOV_START = datetime(2026, 10, 31, 17, 30)
DEC_START = datetime(2026, 11, 30, 17, 30)
JAN_START = datetime(2026, 12, 31, 17, 30)


async def _setup(
    tmp_path, *, effective_from, recorded_at, joined_at=None, transfer=False
):
    db_path = tmp_path / "timing.db"
    sync_engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(sync_engine, tables=TABLES)
    sync_engine.dispose()
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as db:
        role = Role(name="Department User", description="Employee")
        alpha = Department(name="Alpha", is_deleted=False)
        beta = Department(name="Beta", is_deleted=False)
        db.add_all([role, alpha, beta])
        await db.flush()
        executive = Position(
            name="Executive", department_id=alpha.id,
            is_active=True, is_deleted=False,
        )
        manager = Position(
            name="Manager", department_id=alpha.id,
            is_active=True, is_deleted=False,
        )
        technician = Position(
            name="Technician", department_id=beta.id,
            is_active=True, is_deleted=False,
        )
        db.add_all([executive, manager, technician])
        await db.flush()

        # Live state: already promoted (L1 / Manager), or transferred
        # to Beta (L1 / Technician) in the transfer variant.
        live_department = beta if transfer else alpha
        live_position = technician if transfer else manager
        employee = User(
            email="emp@example.com",
            hashed_password="not-a-real-hash",
            first_name="QA",
            last_name="Employee",
            role_id=role.id,
            position_id=live_position.id,
            is_active=True,
            is_deleted=False,
            created_at=joined_at or datetime(2026, 1, 1),
            user_departments=[
                UserDepartment(
                    department_id=live_department.id,
                    user_level="L1",
                    is_deleted=False,
                )
            ],
        )
        old_formula = KPIFormula(
            name="Executive L2 Formula",
            department_id=alpha.id,
            position_id=executive.id,
            position_name="Executive",
            user_level="L2",
            categories=[],
            status=FormulaStatus.ACTIVE,
            is_active=True,
            is_deleted=False,
        )
        new_formula = KPIFormula(
            name="Manager L1 Formula",
            department_id=live_department.id,
            position_id=live_position.id,
            position_name=live_position.name,
            user_level="L1",
            categories=[],
            status=FormulaStatus.ACTIVE,
            is_active=True,
            is_deleted=False,
        )
        november = KPIPeriod(
            label="November 2026",
            start_date=NOV_START,
            end_date=DEC_START,
            status=KPIPeriodStatus.OPEN,
            is_deleted=False,
        )
        december = KPIPeriod(
            label="December 2026",
            start_date=DEC_START,
            end_date=JAN_START,
            status=KPIPeriodStatus.OPEN,
            is_deleted=False,
        )
        db.add_all([employee, old_formula, new_formula, november, december])
        await db.flush()

        if effective_from is not None or recorded_at is not None:
            db.add(
                UserEmploymentHistory(
                    user_id=employee.id,
                    employee_name="QA Employee",
                    old_department_id=alpha.id,
                    old_department_name="Alpha",
                    new_department_id=live_department.id,
                    new_department_name=live_department.name,
                    old_position_id=executive.id,
                    old_position_name="Executive",
                    new_position_id=live_position.id,
                    new_position_name=live_position.name,
                    old_user_level="L2",
                    new_user_level="L1",
                    reason="Promotion",
                    effective_from=effective_from,
                    created_at=recorded_at,
                )
            )
        await db.commit()
        world = {
            "alpha": alpha,
            "beta": beta,
            "employee": employee,
            "old_formula": old_formula,
            "new_formula": new_formula,
            "november": november,
            "december": december,
        }
    return engine, factory, world


async def _load_user(factory, user_id):
    async with factory() as db:
        user = (
            await db.execute(
                select(User)
                .options(
                    selectinload(User.user_departments),
                    selectinload(User.position),
                )
                .where(User.id == user_id)
            )
        ).scalars().first()
        return user


def _run(tmp_path, scenario, **setup_kwargs):
    async def main():
        engine, factory, world = await _setup(tmp_path, **setup_kwargs)
        try:
            await scenario(factory, world)
        finally:
            await engine.dispose()

    asyncio.run(main())


def test_promoted_nov15_november_old_december_new(tmp_path):
    async def scenario(factory, world):
        user = await _load_user(factory, world["employee"].id)
        async with factory() as db:
            november_formula = await KPICalculationEngine.get_formula_for_period(
                db, user, world["november"]
            )
            december_formula = await KPICalculationEngine.get_formula_for_period(
                db, user, world["december"]
            )
        assert november_formula.id == world["old_formula"].id
        assert december_formula.id == world["new_formula"].id

    _run(
        tmp_path,
        scenario,
        effective_from=date(2026, 11, 15),
        recorded_at=datetime(2026, 11, 15, 3, 0),
    )


def test_effective_nov1_november_new(tmp_path):
    async def scenario(factory, world):
        user = await _load_user(factory, world["employee"].id)
        async with factory() as db:
            november_formula = await KPICalculationEngine.get_formula_for_period(
                db, user, world["november"]
            )
        assert november_formula.id == world["new_formula"].id

    _run(
        tmp_path,
        scenario,
        effective_from=date(2026, 11, 1),
        recorded_at=datetime(2026, 11, 1, 3, 0),
    )


def test_backdated_effective_from_wins_over_recording_date(tmp_path):
    async def scenario(factory, world):
        user = await _load_user(factory, world["employee"].id)
        async with factory() as db:
            november_formula = await KPICalculationEngine.get_formula_for_period(
                db, user, world["november"]
            )
        # Recorded Dec 20 but effective Nov 1: November uses NEW.
        assert november_formula.id == world["new_formula"].id

    _run(
        tmp_path,
        scenario,
        effective_from=date(2026, 11, 1),
        recorded_at=datetime(2026, 12, 20, 3, 0),
    )


def test_no_effective_from_uses_recording_date(tmp_path):
    async def scenario(factory, world):
        user = await _load_user(factory, world["employee"].id)
        async with factory() as db:
            november_formula = await KPICalculationEngine.get_formula_for_period(
                db, user, world["november"]
            )
            december_formula = await KPICalculationEngine.get_formula_for_period(
                db, user, world["december"]
            )
        assert november_formula.id == world["old_formula"].id
        assert december_formula.id == world["new_formula"].id

    _run(
        tmp_path,
        scenario,
        effective_from=None,
        recorded_at=datetime(2026, 11, 15, 3, 0),
    )


def test_joined_mid_period_uses_live_employment(tmp_path):
    async def scenario(factory, world):
        user = await _load_user(factory, world["employee"].id)
        async with factory() as db:
            november_formula = await KPICalculationEngine.get_formula_for_period(
                db, user, world["november"]
            )
        # Joined Nov 10 at L1/Manager, no history: first period live.
        assert november_formula.id == world["new_formula"].id

    _run(
        tmp_path,
        scenario,
        effective_from=None,
        recorded_at=None,
        joined_at=datetime(2026, 11, 10),
    )


def test_upload_bulk_context_resolves_as_of(tmp_path):
    async def scenario(factory, world):
        from app.modules.kpi.engine import employment_as_of_bulk
        from app.modules.kpi.upload_router import _load_upload_formula_context

        user = await _load_user(factory, world["employee"].id)
        async with factory() as db:
            formulas, _contracts, _contract = await _load_upload_formula_context(
                db, [user], world["november"]
            )
        assert formulas[user.id].id == world["old_formula"].id

        async with factory() as db:
            employment = await employment_as_of_bulk(
                db, [user], date(2026, 12, 1)
            )
        assert employment[user.id].user_level == "L1"
        assert employment[user.id].position_name == "Manager"

    _run(
        tmp_path,
        scenario,
        effective_from=date(2026, 11, 15),
        recorded_at=datetime(2026, 11, 15, 3, 0),
    )


def test_legacy_month_fallback_resolves_as_of(tmp_path):
    async def scenario(factory, world):
        user = await _load_user(factory, world["employee"].id)
        async with factory() as db:
            # No period contains Feb 2027: legacy month fallback,
            # as-of = Feb 1 -> promotion long effective -> NEW.
            formula, period = (
                await KPICalculationEngine.get_applicable_formula_and_period(
                    db, user, datetime(2027, 2, 10)
                )
            )
        assert period is None
        assert formula.id == world["new_formula"].id

    _run(
        tmp_path,
        scenario,
        effective_from=date(2026, 11, 15),
        recorded_at=datetime(2026, 11, 15, 3, 0),
    )


def test_task_recalc_gate_uses_as_of_level(tmp_path, monkeypatch):
    calls = []

    async def fake_execute(db, user, start, end, period_type, **kwargs):
        calls.append((user.id, start))

    monkeypatch.setattr(
        KPICalculationEngine, "execute_kpi_calculation", staticmethod(fake_execute)
    )

    async def scenario(factory, world):
        async with factory() as db:
            # L2 enabled, L1 disabled in Alpha.
            db.add_all(
                [
                    KPILevelSetting(
                        department_id=world["alpha"].id,
                        level_name="L2",
                        is_enabled=True,
                        is_deleted=False,
                    ),
                    KPILevelSetting(
                        department_id=world["alpha"].id,
                        level_name="L1",
                        is_enabled=False,
                        is_deleted=False,
                    ),
                ]
            )
            await db.commit()

        # November task review: as-of level is L2 (enabled) even
        # though the caller passes the CURRENT level L1.
        async with factory() as db:
            await engine_module.trigger_kpi_recalculation(
                db=db,
                user_level="L1",
                user_id=world["employee"].id,
                target_date=datetime(2026, 11, 20),
                department_id=world["alpha"].id,
            )
        assert len(calls) == 1

        # December: as-of level is L1 (disabled) -> no recalc.
        async with factory() as db:
            await engine_module.trigger_kpi_recalculation(
                db=db,
                user_level="L1",
                user_id=world["employee"].id,
                target_date=datetime(2026, 12, 20),
                department_id=world["alpha"].id,
            )
        assert len(calls) == 1

    _run(
        tmp_path,
        scenario,
        effective_from=date(2026, 11, 15),
        recorded_at=datetime(2026, 11, 15, 3, 0),
    )


def test_transfer_scope_both_admins_may_upload(tmp_path):
    """Zenn (2026-12-15): transferred mid-period -> BOTH old and new
    department admins may upload that period; formula stays as-of
    (old department). Next period only the new department."""
    async def scenario(factory, world):
        from app.modules.kpi.engine import employment_as_of
        from app.modules.kpi.upload_router import (
            _load_upload_formula_context,
            _scoped_users_for_period,
            _user_metadata,
        )

        alpha_scope = {str(world["alpha"].id)}
        beta_scope = {str(world["beta"].id)}
        employee_id = world["employee"].id

        async with factory() as db:
            november_alpha = await _scoped_users_for_period(
                db, alpha_scope, world["november"]
            )
            november_beta = await _scoped_users_for_period(
                db, beta_scope, world["november"]
            )
            december_alpha = await _scoped_users_for_period(
                db, alpha_scope, world["december"]
            )
            december_beta = await _scoped_users_for_period(
                db, beta_scope, world["december"]
            )
        assert employee_id in {user.id for user in november_alpha}
        assert employee_id in {user.id for user in november_beta}
        assert employee_id not in {user.id for user in december_alpha}
        assert employee_id in {user.id for user in december_beta}

        # Old admin's November upload resolves the OLD formula.
        async with factory() as db:
            formulas, _contracts, _contract = await _load_upload_formula_context(
                db, november_alpha, world["november"]
            )
        assert formulas[employee_id].id == world["old_formula"].id

        # Template metadata for November shows the as-of state.
        user = await _load_user(factory, employee_id)
        async with factory() as db:
            employment = await employment_as_of(db, user, date(2026, 11, 1))
        metadata = _user_metadata(user, alpha_scope, employment)
        assert metadata["Department"] == "Alpha"
        assert metadata["Position"] == "EXECUTIVE"
        assert metadata["Level"] == "L2"

    _run(
        tmp_path,
        scenario,
        effective_from=date(2026, 11, 15),
        recorded_at=datetime(2026, 11, 15, 3, 0),
        transfer=True,
    )
