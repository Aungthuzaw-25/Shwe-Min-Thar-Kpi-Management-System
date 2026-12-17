"""Employee detail per-category scores (radar data).

The detail response must carry the engine's real per-category scores
for the detail period: one entry per formula category (name, score,
max_score, weight). A category that genuinely scores 0 keeps its entry
with score 0; a category that is not in the formula gets NO entry.
Stored breakdowns (written at calculation time) are exact by
construction; older records without a stored breakdown fall back to a
live recompute through the same engine path; overridden records show
no breakdown because their displayed total is human-set, not engine
computed.
"""

import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.modules.departments.models import Department, UserDepartment
from app.modules.kpi.engine import KPICalculationEngine
from app.modules.kpi.executive_intelligence_service import (
    get_executive_employee_detail,
)
from app.modules.kpi.models import (
    BaseModel,
    FormulaStatus,
    KPIAssignment,
    KPIFormula,
    KPIPeriod,
    KPIPeriodStatus,
    KPIRecord,
    PeriodType,
)
from app.modules.users.models import Position, Role, User

OCT_START = datetime(2026, 10, 1, tzinfo=UTC)
NOV_START = datetime(2026, 11, 1, tzinfo=UTC)


def _run(coro_factory, tmp_path):
    """File-SQLite world with the full schema (subset schemas break
    engine paths that touch Task/Target/Notification tables)."""
    db_file = tmp_path / "detailcat.db"
    sync_engine = create_engine(f"sqlite:///{db_file}")
    BaseModel.metadata.create_all(sync_engine)
    sync_engine.dispose()
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}", poolclass=None
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _main():
        async with factory() as db:
            return await coro_factory(db)

    try:
        return asyncio.run(_main())
    finally:
        asyncio.run(engine.dispose())


async def _world(db):
    role = Role(name="Employee")
    dept = Department(name="Radar dept")
    db.add_all([role, dept])
    await db.flush()
    position = Position(name="Radar position", department_id=dept.id)
    db.add(position)
    await db.flush()
    user = User(
        email="radar@example.test",
        hashed_password="x",
        first_name="Radar",
        last_name="User",
        role_id=role.id,
        is_active=True,
        is_deleted=False,
    )
    db.add(user)
    await db.flush()
    db.add(
        UserDepartment(
            user_id=user.id, department_id=dept.id, user_level="L2",
            is_deleted=False,
        )
    )
    period = KPIPeriod(
        label="October 2026",
        start_date=OCT_START,
        end_date=NOV_START,
        status=KPIPeriodStatus.OPEN,
        is_deleted=False,
    )
    db.add(period)
    await db.flush()
    formula = KPIFormula(
        name="Radar formula",
        department_id=dept.id,
        user_level="L2",
        categories=[
            {
                "name": "Quality",
                "weight": 60,
                "max_score": 5.0,
                "evaluation_type": "TARGET",
            },
            {
                "name": "Timeliness",
                "weight": 40,
                "max_score": 5.0,
                "evaluation_type": "DEDUCTION",
            },
        ],
        status=FormulaStatus.ACTIVE,
        is_active=True,
        effective_month=None,
    )
    db.add(formula)
    await db.flush()
    db.add(
        KPIAssignment(
            department_id=dept.id,
            position_id=position.id,
            user_id=user.id,
            kpi_formula_id=formula.id,
            kpi_period_id=period.id,
            assigned_at=OCT_START,
            is_deleted=False,
        )
    )
    await db.commit()
    # Upload-style calculation: TARGET actuals exist only in the
    # upload's task_data (H1 gate — without them the engine skips the
    # save entirely). Explicit Quality actual 0.0 -> score 0.0;
    # DEDUCTION Timeliness has no rules -> max.
    await KPICalculationEngine.execute_kpi_calculation(
        db, user, OCT_START, NOV_START, PeriodType.MONTHLY,
        task_data={"Quality": 0.0},
    )
    period.status = KPIPeriodStatus.FINALIZED
    await db.commit()
    return user, dept, period, formula


def _by_name(detail):
    return {entry.category: entry for entry in detail.category_scores}


def test_stored_breakdown_matches_engine_total(tmp_path):
    async def _case(db):
        user, dept, period, formula = await _world(db)
        record = (
            await db.execute(select(KPIRecord))
        ).scalars().one()
        assert record.category_scores is not None
        assert len(record.category_scores) == 2
        detail = await get_executive_employee_detail(
            db,
            user_id=user.id,
            period_id=period.id,
            scope_user_ids=[user.id],
            department_ids=[dept.id],
        )
        assert detail is not None
        assert detail.category_scores is not None
        by_name = _by_name(detail)
        assert set(by_name) == {"Quality", "Timeliness"}
        assert by_name["Quality"].score == 0.0
        assert by_name["Quality"].max_score == 5.0
        assert by_name["Quality"].weight == pytest.approx(0.6)
        assert by_name["Timeliness"].score == 5.0
        assert by_name["Timeliness"].max_score == 5.0
        assert by_name["Timeliness"].weight == pytest.approx(0.4)
        total = sum(
            entry.score * entry.weight
            for entry in detail.category_scores
        )
        assert total == pytest.approx(detail.weighted_score)
        assert detail.weighted_score == 2.0
        assert detail.percentage == 40.0
        # Existing fields untouched.
        assert detail.formula_name == formula.name
        assert detail.category_intelligence.status == "unavailable"
        assert detail.history == []

    _run(_case, tmp_path)


def test_fallback_recompute_for_old_record(tmp_path):
    async def _case(db):
        user, dept, period, _formula = await _world(db)
        record = (
            await db.execute(select(KPIRecord))
        ).scalars().one()
        record.category_scores = None
        await db.commit()
        detail = await get_executive_employee_detail(
            db,
            user_id=user.id,
            period_id=period.id,
            scope_user_ids=[user.id],
            department_ids=[dept.id],
        )
        assert detail is not None
        assert detail.category_scores is not None
        by_name = _by_name(detail)
        assert by_name["Quality"].score == 0.0
        assert by_name["Timeliness"].score == 5.0
        total = sum(
            entry.score * entry.weight
            for entry in detail.category_scores
        )
        assert total == pytest.approx(detail.weighted_score)

    _run(_case, tmp_path)


def test_overridden_record_shows_no_breakdown(tmp_path):
    async def _case(db):
        user, dept, period, _formula = await _world(db)
        record = (
            await db.execute(select(KPIRecord))
        ).scalars().one()
        assert record.category_scores is not None
        record.is_overridden = True
        record.weighted_score = 4.0
        record.percentage = 80.0
        await db.commit()
        detail = await get_executive_employee_detail(
            db,
            user_id=user.id,
            period_id=period.id,
            scope_user_ids=[user.id],
            department_ids=[dept.id],
        )
        assert detail is not None
        assert detail.category_scores is None
        assert detail.weighted_score == 4.0

    _run(_case, tmp_path)


def test_gating_and_non_finalized_period_unchanged(tmp_path):
    async def _case(db):
        user, dept, period, _formula = await _world(db)
        other = User(
            email="other@example.test",
            hashed_password="x",
            first_name="Other",
            last_name="User",
            role_id=user.role_id,
            is_active=True,
            is_deleted=False,
        )
        db.add(other)
        await db.commit()
        assert (
            await get_executive_employee_detail(
                db,
                user_id=user.id,
                period_id=period.id,
                scope_user_ids=[other.id],
                department_ids=[dept.id],
            )
        ) is None
        period.status = KPIPeriodStatus.OPEN
        await db.commit()
        assert (
            await get_executive_employee_detail(
                db,
                user_id=user.id,
                period_id=period.id,
                scope_user_ids=[user.id],
                department_ids=[dept.id],
            )
        ) is None

    _run(_case, tmp_path)
