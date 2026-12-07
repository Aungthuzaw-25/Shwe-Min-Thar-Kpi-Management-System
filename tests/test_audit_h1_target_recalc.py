"""Audit H1 (2026-12-02): every non-upload recalculation zeroed TARGET scores.

TARGET actuals exist only in the monthly upload's task_data. A task
review, a weekly/monthly rollup, an explicit recalc or a bulk recalc
runs with task_data=None, so every TARGET category scored 0.0 and the
stored record was overwritten (100% EXCELLENT -> 40% FAIR after one
task review). The fix gates those recalcs in the engine: a formula
with TARGET categories and no TARGET actuals supplied is skipped and
the stored score is kept. TARGET formulas change only via upload.
"""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.security import get_password_hash
from app.database.connection import Base
from app.modules.departments.models import Department, UserDepartment
from app.modules.kpi.engine import (
    KPICalculationContext,
    KPICalculationEngine,
    trigger_kpi_recalculation,
)
from app.modules.kpi.engine_helpers import missing_target_actuals
from app.modules.kpi.models import (
    FormulaStatus,
    KPIAssignment,
    KPIFormula,
    KPILevelSetting,
    KPIPeriod,
    KPIPeriodStatus,
    KPIRecord,
    PeriodType,
)
from app.modules.kpi.period_ranges import calendar_period_range
from app.modules.targets.models import MetricType, Target
from app.modules.users.models import Position, Role, User

PASSWORD = "StrongPass!123"
DEC_15 = datetime(2026, 12, 15)
# Naive-UTC Yangon boundaries for December 2026 (stored datetimes are
# interpreted as UTC, then shown as Yangon).
PERIOD_START = datetime(2026, 11, 30, 17, 30)
PERIOD_END = datetime(2026, 12, 31, 17, 30)


def _target_formula():
    return SimpleNamespace(categories=[
        {"name": "Sales", "weight": 1.0, "max_score": 5.0,
         "evaluation_type": "TARGET", "direction": "HIGHER"},
    ])


def test_missing_target_actuals_unit():
    """The gate helper: key presence counts, not the value."""
    assert missing_target_actuals(_target_formula(), None) is True
    assert missing_target_actuals(_target_formula(), {}) is True
    assert missing_target_actuals(_target_formula(), {"sales": 100.0}) is False
    # An explicit 0.0 actual is a real upload value, not a missing one.
    assert missing_target_actuals(_target_formula(), {"sales": 0.0}) is False
    # Whitespace/case variants match after standardisation.
    assert missing_target_actuals(_target_formula(), {"  Sales  ": 50.0}) is False
    # A formula with no TARGET categories never gates.
    deduction_only = SimpleNamespace(categories=[
        {"name": "Late", "weight": 1.0, "evaluation_type": "DEDUCTION"},
    ])
    assert missing_target_actuals(deduction_only, None) is False
    # Mixed: one TARGET actual present is enough to let it through.
    mixed = SimpleNamespace(categories=[
        {"name": "Sales", "weight": 0.6, "evaluation_type": "TARGET"},
        {"name": "Late", "weight": 0.4, "evaluation_type": "DEDUCTION"},
    ])
    assert missing_target_actuals(mixed, {"late": 1.0}) is True
    assert missing_target_actuals(mixed, {"sales": 50.0}) is False
    # An empty-named TARGET category is not a real category.
    unnamed = SimpleNamespace(categories=[
        {"name": "", "weight": 1.0, "evaluation_type": "TARGET"},
    ])
    assert missing_target_actuals(unnamed, None) is False


async def _make_world(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/h1.sqlite")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c))
    ids = {}
    async with factory() as db:
        dept_id = UUID("aa000000-0000-0000-0000-0000000000a1")
        role_id = UUID("aa000000-0000-0000-0000-0000000000a2")
        pos_id = UUID("aa000000-0000-0000-0000-0000000000a3")
        emp_id = UUID("aa000000-0000-0000-0000-0000000000a4")
        emp2_id = UUID("aa000000-0000-0000-0000-0000000000a5")
        period_id = UUID("aa000000-0000-0000-0000-0000000000a6")
        target_formula_id = UUID("aa000000-0000-0000-0000-0000000000a7")
        deduction_formula_id = UUID("aa000000-0000-0000-0000-0000000000a8")
        db.add(Department(id=dept_id, name="Sales"))
        db.add(Role(id=role_id, name="Department User"))
        db.add(Position(id=pos_id, name="Sales Rep", department_id=dept_id))
        await db.flush()
        for uid, email in ((emp_id, "emp@example.com"), (emp2_id, "emp2@example.com")):
            db.add(User(
                id=uid, email=email, first_name=email.split("@")[0],
                last_name="Test", hashed_password=get_password_hash(PASSWORD),
                local_password_enabled=True, must_change_password=False,
                is_active=True, role_id=role_id, position_id=pos_id,
            ))
            db.add(UserDepartment(user_id=uid, department_id=dept_id, user_level="L2"))
        db.add(KPILevelSetting(department_id=dept_id, level_name="L2", is_enabled=True))
        db.add(KPIPeriod(
            id=period_id, label="December 2026",
            start_date=PERIOD_START, end_date=PERIOD_END,
            status=KPIPeriodStatus.OPEN,
        ))
        db.add(KPIFormula(
            id=target_formula_id, name="Sales 2026", department_id=dept_id,
            user_level="L2", status=FormulaStatus.ACTIVE, is_active=True,
            categories=[{"name": "Sales", "weight": 1.0, "max_score": 5.0,
                         "evaluation_type": "TARGET", "direction": "HIGHER"}],
            effective_month=None,
        ))
        db.add(KPIFormula(
            id=deduction_formula_id, name="Support 2026", department_id=dept_id,
            user_level="L2", status=FormulaStatus.ACTIVE, is_active=True,
            categories=[{"name": "Discipline", "weight": 1.0, "max_score": 5.0,
                         "evaluation_type": "DEDUCTION"}],
            effective_month=None,
        ))
        db.add(Target(
            name="Sales", department_id=dept_id, target_value=100.0,
            metric_type=MetricType.COUNT, target_month="2026-12",
        ))
        now = datetime.now(timezone.utc)
        for uid, formula_id in ((emp_id, target_formula_id), (emp2_id, deduction_formula_id)):
            db.add(KPIAssignment(
                department_id=dept_id, position_id=pos_id, user_id=uid,
                kpi_formula_id=formula_id, kpi_period_id=period_id,
                assigned_at=now,
            ))
        await db.commit()
        ids.update(
            dept_id=dept_id, emp_id=emp_id, emp2_id=emp2_id,
            period_id=period_id, target_formula_id=target_formula_id,
        )
    return engine, factory, ids


async def _record(factory, user_id):
    async with factory() as fresh:
        record = (await fresh.execute(
            select(KPIRecord).where(KPIRecord.user_id == user_id)
        )).scalars().first()
        return record


async def _upload(db, user_id, task_data):
    # calculate_monthly_kpi_for_user returns None by design (it is a
    # fire-and-forget helper); the real upload worker calls the engine
    # directly. Re-read the stored record instead.
    user = await db.get(User, user_id)
    await KPICalculationEngine.calculate_monthly_kpi_for_user(
        db, user, DEC_15, task_data,
    )
    return (await db.execute(
        select(KPIRecord).where(KPIRecord.user_id == user_id)
    )).scalars().first()


def test_task_review_trigger_keeps_target_score(tmp_path):
    """H1 regression: a task-review recalc must not zero the TARGET score."""
    async def _case():
        engine, factory, ids = await _make_world(tmp_path)
        try:
            async with factory() as db:
                saved = await _upload(db, ids["emp_id"], {"sales": 100.0})
                assert saved is not None
                assert saved.percentage == 100.0
                record_id = saved.id
            async with factory() as db:
                await trigger_kpi_recalculation(
                    db=db, user_level="L2", user_id=ids["emp_id"],
                    target_date=DEC_15,
                )
                await db.commit()
            record = await _record(factory, ids["emp_id"])
            assert record.id == record_id
            assert record.percentage == 100.0
            assert record.weighted_score == 5.0
        finally:
            await engine.dispose()
    asyncio.run(_case())


def test_monthly_rollup_keeps_target_score(tmp_path):
    """H1 regression: the monthly rollup (same engine call, no task_data)
    must not zero the TARGET score either."""
    async def _case():
        engine, factory, ids = await _make_world(tmp_path)
        try:
            async with factory() as db:
                saved = await _upload(db, ids["emp_id"], {"sales": 100.0})
                assert saved.percentage == 100.0
            period_range = calendar_period_range(PeriodType.MONTHLY, DEC_15)
            async with factory() as db:
                user = await db.get(User, ids["emp_id"])
                await KPICalculationEngine.execute_kpi_calculation(
                    db, user,
                    period_range.start_inclusive, period_range.end_exclusive,
                    PeriodType.MONTHLY,
                )
                await db.commit()
            record = await _record(factory, ids["emp_id"])
            assert record.percentage == 100.0
            assert record.weighted_score == 5.0
        finally:
            await engine.dispose()
    asyncio.run(_case())


def test_explicit_recalc_keeps_target_score(tmp_path):
    """H1 regression: POST /calculate/explicit (context path, never
    carries task_data) must not zero the TARGET score either."""
    async def _case():
        engine, factory, ids = await _make_world(tmp_path)
        try:
            async with factory() as db:
                saved = await _upload(db, ids["emp_id"], {"sales": 100.0})
                assert saved.percentage == 100.0
                record_id = saved.id
                # SQLite stores tz-aware datetimes WITHOUT offset, so the
                # record's aware boundaries read back naive and the
                # explicit path's boundary check would fail on the
                # read-back values (on Postgres the offset round-trips).
                # Store the same naive-UTC instants as the period, so
                # the check sees what Postgres would return.
                saved.period_start = PERIOD_START
                saved.period_end = PERIOD_END
                await db.commit()
            async with factory() as db:
                result = await KPICalculationEngine.execute_kpi_calculation(
                    db, context=KPICalculationContext(record_id=record_id),
                )
                assert result is None  # gated, like frozen/overridden
                await db.commit()
            record = await _record(factory, ids["emp_id"])
            assert record.percentage == 100.0
        finally:
            await engine.dispose()
    asyncio.run(_case())


def test_upload_still_updates_target_score(tmp_path):
    """The gate must not block the upload path: a re-upload with a new
    actual recalculates the TARGET score normally."""
    async def _case():
        engine, factory, ids = await _make_world(tmp_path)
        try:
            async with factory() as db:
                saved = await _upload(db, ids["emp_id"], {"sales": 100.0})
                assert saved.percentage == 100.0
            async with factory() as db:
                saved = await _upload(db, ids["emp_id"], {"sales": 50.0})
                assert saved is not None
                assert saved.percentage == 50.0
                assert saved.weighted_score == 2.5
        finally:
            await engine.dispose()
    asyncio.run(_case())


def test_deduction_only_formula_still_recalculates(tmp_path):
    """The gate is TARGET-specific: a DEDUCTION-only formula still
    recalculates (and saves) through the task-review trigger."""
    async def _case():
        engine, factory, ids = await _make_world(tmp_path)
        try:
            async with factory() as db:
                await trigger_kpi_recalculation(
                    db=db, user_level="L2", user_id=ids["emp2_id"],
                    target_date=DEC_15,
                )
                await db.commit()
            record = await _record(factory, ids["emp2_id"])
            assert record is not None
            assert record.percentage == 100.0
        finally:
            await engine.dispose()
    asyncio.run(_case())
