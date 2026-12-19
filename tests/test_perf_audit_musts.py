"""Perf MUSTs (2026-12-02 re-audit) — behavior tests.

Statement counts live in the probe (~/workspace/perf-probe/probe_musts.py,
before/after logs there); these tests pin the behavior each fix must
preserve: rollup isolation (M2), batched departed counts + pagination
(M4), one-session over-achievement flush (M5), background-by-default
/calculate (M6). M1 is covered by the updated upload tests (202 +
worker FAILED); M3 ships with the slow-pages branch (93cbb19).
"""

import asyncio
import tempfile
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.security import get_password_hash
from app.database.connection import Base


def _world(tmp_path, name):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}")
    return engine, async_sessionmaker(engine, expire_on_commit=False)


# --------------------------------------------------------------------- M2
async def _seed_m2(tmp_path, ambiguous=True):
    from app.background_jobs import scheduler as sched
    from app.modules.departments.models import Department, UserDepartment
    from app.modules.kpi.models import (
        FormulaScope, FormulaStatus, KPIAssignment, KPIFormula,
        KPIPeriod, KPIPeriodStatus, KPIScoringRuleItem, PeriodType,
    )
    from app.modules.kpi.period_ranges import calendar_period_range
    from app.modules.users.models import Position, Role, User

    engine, factory = _world(tmp_path, "m2.db")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c))
    today = date.today()
    last_month_start = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    prange = calendar_period_range(PeriodType.MONTHLY, last_month_start)
    async with factory() as db:
        dept = Department(name="M2 dept")
        role = Role(name="Department User")
        db.add_all([dept, role])
        await db.flush()
        pos = Position(name="M2 rep", department_id=dept.id)
        db.add(pos)
        await db.flush()
        period = KPIPeriod(
            label=f"M2 {last_month_start:%Y-%m}",
            start_date=prange.start_inclusive.astimezone(UTC).replace(tzinfo=None),
            end_date=prange.end_exclusive.astimezone(UTC).replace(tzinfo=None),
            status=KPIPeriodStatus.OPEN, is_deleted=False,
        )
        formula = KPIFormula(
            name="M2 formula", department_id=dept.id, position_id=pos.id,
            position_name=pos.name, user_level="L2",
            categories=[{"name": "Discipline", "weight": 1.0, "max_score": 5.0,
                         "evaluation_type": "DEDUCTION"}],
            scope=FormulaScope.DEPARTMENT, is_active=True,
            status=FormulaStatus.ACTIVE,
            effective_month=last_month_start.strftime("%Y-%m"),
            version=1, is_deleted=False,
        )
        formula2 = KPIFormula(
            name="M2 formula 2", department_id=dept.id, position_id=pos.id,
            position_name=pos.name, user_level="L2",
            categories=[{"name": "Discipline", "weight": 1.0, "max_score": 5.0,
                         "evaluation_type": "DEDUCTION"}],
            scope=FormulaScope.DEPARTMENT, is_active=True,
            status=FormulaStatus.ACTIVE,
            effective_month=last_month_start.strftime("%Y-%m"),
            version=2, is_deleted=False,
        )
        db.add_all([period, formula, formula2])
        await db.flush()
        users = []
        for i in range(6):
            users.append(User(
                email=f"m2-{i}-{uuid.uuid4()}@example.test",
                hashed_password=get_password_hash("StrongPass!123"),
                first_name="M2", last_name=f"User {i}", role_id=role.id,
                position=pos, is_active=True, is_deleted=False,
                user_departments=[UserDepartment(department_id=dept.id,
                                                 user_level="L2", is_deleted=False)],
            ))
        db.add_all(users)
        await db.flush()
        for u in users:
            db.add(KPIAssignment(department_id=dept.id, position_id=pos.id,
                                 user_id=u.id, kpi_formula_id=formula.id,
                                 kpi_period_id=period.id,
                                 assigned_at=datetime.now(UTC)))
        # User #3: a second assignment to a DIFFERENT formula for the
        # same period -> resolution raises ValueError (ambiguous).
        # Skipped when ambiguous=False (the finalize test needs all
        # six users resolvable, so only the finalize can fail them).
        if ambiguous:
            db.add(KPIAssignment(department_id=dept.id, position_id=pos.id,
                                 user_id=users[3].id, kpi_formula_id=formula2.id,
                                 kpi_period_id=period.id,
                                 assigned_at=datetime.now(UTC)))
        await db.commit()
        return engine, factory, [u.id for u in users], period.id


def test_monthly_rollup_isolates_one_bad_user(tmp_path):
    """M2: one ambiguous user must not abort the rollup — the other
    five still get records, the bad user gets none, no exception."""

    async def scenario():
        from app.modules.kpi.models import KPIRecord
        from app.background_jobs import scheduler as sched

        engine, factory, user_ids, period_id = await _seed_m2(tmp_path)
        try:
            with patch.object(sched, "AsyncSessionLocal", factory):
                await sched.generate_monthly_kpi()
            async with factory() as db:
                rows = (await db.execute(
                    select(KPIRecord.user_id).where(
                        KPIRecord.kpi_period_id == period_id
                    )
                )).scalars().all()
            assert sorted(user_ids.index(uid) for uid in rows) == [0, 1, 2, 4, 5]
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_monthly_rollup_stops_writing_after_mid_rollup_finalize(tmp_path):
    """M2 fix-up (Core): a period finalized MID-rollup must stop
    later users from writing. The engine's per-user
    _ensure_period_open re-fetches the period row FRESH (SELECT by
    id ... FOR UPDATE) instead of trusting the in-memory object,
    and each user's execute commits (expiring the session's
    objects) — so the check sees a finalize committed by another
    session. The spy finalizes via a SEPARATE session after user
    #0, exactly like an admin request landing mid-rollup."""

    async def scenario():
        from app.background_jobs import scheduler as sched
        from app.modules.kpi.engine import KPICalculationEngine
        from app.modules.kpi.models import KPIPeriod, KPIPeriodStatus, KPIRecord

        engine, factory, user_ids, period_id = await _seed_m2(
            tmp_path, ambiguous=False
        )
        finalized = {"done": False}
        orig_execute = KPICalculationEngine.execute_kpi_calculation

        async def spy(*args, **kwargs):
            result = await orig_execute(*args, **kwargs)
            if not finalized["done"]:
                finalized["done"] = True
                async with factory() as db2:
                    row = await db2.get(KPIPeriod, period_id)
                    row.status = KPIPeriodStatus.FINALIZED
                    await db2.commit()
            return result

        try:
            with (
                patch.object(sched, "AsyncSessionLocal", factory),
                patch.object(KPICalculationEngine, "execute_kpi_calculation", spy),
            ):
                await sched.generate_monthly_kpi()
            async with factory() as db:
                rows = (await db.execute(
                    select(KPIRecord.user_id).where(
                        KPIRecord.kpi_period_id == period_id
                    )
                )).scalars().all()
            # Only user #0 (calculated before the finalize) has a
            # record — users #1..5 must have been refused.
            assert rows == [user_ids[0]]
        finally:
            await engine.dispose()

    asyncio.run(scenario())


# --------------------------------------------------------------------- M4
async def _seed_m4(tmp_path):
    from app.models.departed_identity import DepartedIdentity
    from app.modules.kpi.models import KPIRecord, PeriodType
    from app.modules.tasks.models.task import Task, TaskStatus
    from app.modules.users.models import Role, User

    engine, factory = _world(tmp_path, "m4.db")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c))
    async with factory() as db:
        role = Role(name="Super Admin")
        db.add(role)
        await db.flush()
        sa = User(email=f"sa-{uuid.uuid4()}@example.test",
                  hashed_password=get_password_hash("StrongPass!123"),
                  first_name="SA", last_name="Root", role_id=role.id,
                  is_active=True, is_deleted=False)
        db.add(sa)
        await db.flush()
        identities = [
            DepartedIdentity(
                original_user_id=uuid.uuid4(), employee_name=f"Dep {i}",
                email=f"dep-{i}@example.test", department_name="Sales",
                resigned_at=datetime.now(UTC), is_deleted=False,
            )
            for i in range(5)
        ]
        db.add_all(identities)
        await db.flush()
        for ident in identities:
            for _ in range(3):
                db.add(KPIRecord(user_id=uuid.uuid4(), kpi_period_id=uuid.uuid4(),
                                 period_type=PeriodType.MONTHLY,
                                 period_start=datetime(2026, 11, 1),
                                 period_end=datetime(2026, 12, 1),
                                 raw_score=4.0, weighted_score=4.0, percentage=80.0,
                                 departed_identity_id=ident.id))
            for j in range(2):
                db.add(Task(title=f"t{j}", status=TaskStatus.COMPLETED,
                            departed_identity_id=ident.id))
        await db.commit()
        sa_id = sa.id
    async with factory() as db:
        sa_loaded = (await db.execute(
            select(User).where(User.id == sa_id).options(selectinload(User.role))
        )).scalars().first()
    return engine, factory, sa_loaded


def test_departed_list_batches_counts_and_paginates(tmp_path):
    """M4: one GROUP BY per table for the whole page (not 2 COUNTs
    per identity); counts stay exact; limit/offset paginate."""

    async def scenario():
        from app.modules.system import retention_router as rr

        engine, factory, sa = await _seed_m4(tmp_path)
        try:
            async with factory() as db:
                payload = await rr.list_departed_identities(
                    db=db, current_user=sa, limit=100, offset=0
                )
            assert len(payload) == 5
            assert all(
                item["kpi_records"] == 3 and item["completed_tasks"] == 2
                for item in payload
            )
            async with factory() as db:
                page = await rr.list_departed_identities(
                    db=db, current_user=sa, limit=2, offset=0
                )
            assert len(page) == 2
            async with factory() as db:
                page2 = await rr.list_departed_identities(
                    db=db, current_user=sa, limit=2, offset=2
                )
            assert len(page2) == 2
            assert {item["id"] for item in page}.isdisjoint(
                {item["id"] for item in page2}
            )
        finally:
            await engine.dispose()

    asyncio.run(scenario())


# --------------------------------------------------------------------- M5
def test_flush_writes_batch_and_dedups_on_second_flush(tmp_path):
    """M5: the default-notifier flush writes all notices on one
    session (no per-notice session/commit) and sends nothing the
    second time (dedup)."""

    async def scenario():
        from app.modules.kpi import overachievement as oa
        from app.modules.notifications import service as notif_service
        from app.modules.notifications.models import Notification
        from app.modules.users.models import Role, User
        from sqlalchemy import func

        engine, factory = _world(tmp_path, "m5.db")
        async with engine.begin() as conn:
            await conn.run_sync(lambda c: Base.metadata.create_all(c))
        async with factory() as db:
            sa_role = Role(name="Super Admin")
            admin_role = Role(name="Admin")
            db.add_all([sa_role, admin_role])
            await db.flush()
            for i, r in enumerate([sa_role, admin_role]):
                db.add(User(email=f"m5-{i}-{uuid.uuid4()}@example.test",
                            hashed_password=get_password_hash("StrongPass!123"),
                            first_name="M5", last_name=f"R{i}", role_id=r.id,
                            is_active=True, is_deleted=False))
            await db.commit()
        emp_id = uuid.uuid4()
        pending = [
            {
                "employee_id": emp_id,
                "employee_name": "M5 Employee",
                "period_type": "MONTHLY",
                "period_start": datetime(2026, 11, 1) + timedelta(days=i),
                "exceedances": [
                    {"category": "Sales", "exceeded": True, "target_value": 100,
                     "actual_value": 150, "exceeded_pct": 50},
                    {"category": "Support", "exceeded": True, "target_value": 10,
                     "actual_value": 12, "exceeded_pct": 20},
                ],
            }
            for i in range(5)
        ]
        with patch.object(notif_service, "AsyncSessionLocal", factory):
            async with factory() as db:
                sent = await oa.flush_pending_notifications(db, pending)
                assert len(sent) == 20
                count = (await db.execute(
                    select(func.count()).select_from(Notification)
                )).scalar_one()
                assert count == 20
                sent2 = await oa.flush_pending_notifications(db, pending)
                assert sent2 == []
                count2 = (await db.execute(
                    select(func.count()).select_from(Notification)
                )).scalar_one()
                assert count2 == 20
        await engine.dispose()

    asyncio.run(scenario())


# --------------------------------------------------------------------- M6
def test_calculate_defaults_to_background():
    """M6: /calculate runs in the background unless the caller
    explicitly asks for sync (run_in_background=false)."""
    from app.modules.kpi import router as kpi_router
    from app.modules.kpi import service as kpi_service
    from app.modules.kpi.schemas import BulkKpiCalculationRequest

    assert BulkKpiCalculationRequest(
        start_date=datetime(2026, 1, 1), end_date=datetime(2026, 2, 1)
    ).run_in_background is True
    assert BulkKpiCalculationRequest(
        start_date=datetime(2026, 1, 1), end_date=datetime(2026, 2, 1),
        run_in_background=False,
    ).run_in_background is False


@pytest.mark.asyncio
async def test_calculate_endpoint_without_flag_runs_background(monkeypatch):
    from app.modules.kpi import router as kpi_router
    from app.modules.kpi.schemas import BulkKpiCalculationRequest

    registered = []

    class _BackgroundTasks:
        def add_task(self, callback, *args):
            registered.append((callback, args))

    async def authorized_users(_db, _current_user, requested_ids=None):
        return requested_ids or [uuid.uuid4()]

    async def fail_sync(*_args, **_kwargs):
        raise AssertionError("sync path must not run by default")

    monkeypatch.setattr(kpi_router, "enforce_permission", lambda *_args: None)
    monkeypatch.setattr(kpi_router, "_authorized_active_user_ids", authorized_users)
    monkeypatch.setattr(kpi_router.kpi_service, "bulk_calculate_kpis", fail_sync)

    result = await kpi_router.bulk_calculate_endpoint(
        BulkKpiCalculationRequest(
            user_ids=[uuid.uuid4()],
            start_date=datetime(2026, 1, 1),
            end_date=datetime(2026, 2, 1),
        ),
        _BackgroundTasks(),
        object(),
        SimpleNamespace(),
    )
    assert result == {"detail": "Bulk KPI calculation started in background."}
    assert len(registered) == 1
    assert registered[0][0] is kpi_router.kpi_service.run_bulk_kpi_calculation_background
