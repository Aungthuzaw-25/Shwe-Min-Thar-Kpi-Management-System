"""Timeliness category name detection (bug 2026-12-17).

The system spelling is အချိန်မှီမတင်ပြခြင်း (မှီ), but Zenn typed
အချိန်မီတင်ပြခြင်း (မီ) — the substring check for အချိန်မှီ missed it,
so the builder rejected the save and the backend would have kept the
user's category AND auto-added a second canonical one. Detection now
accepts both spellings plus Late Submission / Timeliness (normalized),
in schemas, rule suggestions, and the builder JS. The canonical
stored name is unchanged.
"""

import pytest

from app.modules.kpi.rule_suggestions import _is_system_timeliness_category
from app.modules.kpi.models import KPIScoringRuleItem
from app.modules.kpi.schemas import (
    TIMELINESS_CATEGORY_NAME,
    KPIFormulaCreate,
    _is_timeliness_category_name,
)

VARIANTS = [
    "အချိန်မှီမတင်ပြခြင်း",  # canonical system spelling
    "အချိန်မီတင်ပြခြင်း",  # Zenn's spelling (မီ, no ှ)
    "အချိန်မီ တင်ပြခြင်း",
    "အချိန်မှီမတင်ပြခြင်း (Late Submission)",
    "Late Submission",
    "late submission",
    "Timeliness",
    "timeliness of submission",
    "နောက်ကျတင်ပြခြင်း",
]


@pytest.mark.parametrize("name", VARIANTS)
def test_detection_accepts_variants(name):
    assert _is_timeliness_category_name(name)
    assert _is_system_timeliness_category(name)


@pytest.mark.parametrize("name", ["Sales", "Attendance", "Cash Handling", ""])
def test_detection_rejects_unrelated(name):
    assert not _is_timeliness_category_name(name)
    assert not _is_system_timeliness_category(name)


def _formula(categories):
    return KPIFormulaCreate(
        name="QA Formula",
        department_id="11111111-1111-4111-8111-111111111111",
        user_level="L2",
        position_name="Executive",
        categories=categories,
    )


@pytest.mark.parametrize("name", VARIANTS)
def test_variant_normalizes_to_single_canonical_category(name):
    formula = _formula(
        [
            {"name": "Sales", "weight": 0.9, "evaluation_type": "TARGET"},
            {"name": name, "weight": 0.1, "evaluation_type": "DEDUCTION"},
        ]
    )
    names = [cat.name for cat in formula.categories]
    assert names.count(TIMELINESS_CATEGORY_NAME) == 1
    assert len(formula.categories) == 2
    timeliness = next(
        cat for cat in formula.categories if cat.name == TIMELINESS_CATEGORY_NAME
    )
    assert timeliness.weight >= 0.01
    assert abs(sum(cat.weight for cat in formula.categories) - 1.0) < 1e-9


def test_no_timeliness_category_is_auto_added_at_one_percent():
    # Backend contract: missing timeliness is auto-added at >=1% with
    # weights rebalanced (the builder JS still blocks the save with a
    # toast; the API never stores a formula without the category).
    formula = _formula(
        [{"name": "Sales", "weight": 1.0, "evaluation_type": "TARGET"}]
    )
    names = [cat.name for cat in formula.categories]
    assert TIMELINESS_CATEGORY_NAME in names
    timeliness = next(
        cat for cat in formula.categories if cat.name == TIMELINESS_CATEGORY_NAME
    )
    assert timeliness.weight >= 0.01
    assert abs(sum(cat.weight for cat in formula.categories) - 1.0) < 1e-9


# --- G1: default late bands -------------------------------------------------


def test_auto_added_timeliness_has_default_bands():
    formula = _formula(
        [{"name": "Sales", "weight": 1.0, "evaluation_type": "TARGET"}]
    )
    timeliness = next(
        cat for cat in formula.categories if cat.name == TIMELINESS_CATEGORY_NAME
    )
    assert len(timeliness.deductions) == 1
    bands = {(rule.value, rule.deduct_score) for rule in timeliness.deductions[0].rules}
    assert bands == {(1, 2), (3, 4)}


def test_empty_timeliness_deductions_filled_on_save():
    formula = _formula(
        [
            {"name": "Sales", "weight": 0.9, "evaluation_type": "TARGET"},
            {
                "name": "အချိန်မီတင်ပြခြင်း",
                "weight": 0.1,
                "evaluation_type": "DEDUCTION",
                "deductions": [],
            },
        ]
    )
    timeliness = next(
        cat for cat in formula.categories if cat.name == TIMELINESS_CATEGORY_NAME
    )
    assert timeliness.deductions


def test_custom_timeliness_rules_kept():
    formula = _formula(
        [
            {"name": "Sales", "weight": 0.9, "evaluation_type": "TARGET"},
            {
                "name": TIMELINESS_CATEGORY_NAME,
                "weight": 0.1,
                "evaluation_type": "DEDUCTION",
                "deductions": [
                    {
                        "name": "Late",
                        "measure_type": "count",
                        "rules": [{"operator": ">=", "value": 2, "deduct_score": 1}],
                    }
                ],
            },
        ]
    )
    timeliness = next(
        cat for cat in formula.categories if cat.name == TIMELINESS_CATEGORY_NAME
    )
    assert timeliness.deductions[0].name == "Late"


# --- G3: manual timeliness value ignored ------------------------------------


def test_manual_timeliness_value_stripped():
    from types import SimpleNamespace

    from app.modules.kpi.engine import _strip_manual_timeliness

    formula = SimpleNamespace(
        categories=[
            {
                "name": TIMELINESS_CATEGORY_NAME,
                "deductions": [{"name": "Late Submission"}],
            },
            {"name": "Sales", "deductions": []},
        ]
    )
    manual = {TIMELINESS_CATEGORY_NAME: 5, "Late Submission": 3, "Sales": 80}
    assert _strip_manual_timeliness(formula, manual) == {"Sales": 80}


# --- G4: shared late flag ----------------------------------------------------


def test_apply_late_flag():
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.modules.tasks.service import apply_late_flag

    now = datetime(2026, 12, 17, tzinfo=UTC)
    late = SimpleNamespace(
        due_date=now - timedelta(days=5), grace_period_days=2,
        is_late=False, late_days=0,
    )
    apply_late_flag(late, now)
    assert late.is_late is True and late.late_days == 3

    within_grace = SimpleNamespace(
        due_date=now - timedelta(days=2), grace_period_days=2,
        is_late=True, late_days=9,
    )
    apply_late_flag(within_grace, now)
    assert within_grace.is_late is False and within_grace.late_days == 0

    own = SimpleNamespace(
        due_date=now - timedelta(days=5), grace_period_days=0,
        is_late=True, late_days=5, owner_id="u1", assigner_id="u1",
    )
    apply_late_flag(own, now)
    assert own.is_late is False and own.late_days == 0

    no_due = SimpleNamespace(due_date=None, is_late=False, late_days=0)
    apply_late_flag(no_due, now)
    assert no_due.is_late is False


# --- G2: never-submitted overdue counts as late ------------------------------


def test_never_submitted_overdue_counts_as_late(tmp_path):
    import asyncio
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    from uuid import uuid4

    from sqlalchemy import create_engine
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.database.base import Base
    from app.modules.kpi.engine import _collect_deductions
    from app.modules.tasks.models.task import Task, TaskStatus
    from app.modules.tasks.models.task_review import TaskReview

    async def scenario():
        db_path = tmp_path / "g2.db"
        sync_engine = create_engine(f"sqlite:///{db_path}")
        Base.metadata.create_all(
            sync_engine,
            tables=[Task.__table__, TaskReview.__table__, KPIScoringRuleItem.__table__],
        )
        sync_engine.dispose()
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        factory = async_sessionmaker(engine, expire_on_commit=False)
        now = datetime.now(UTC)
        period_start = now - timedelta(days=30)
        period_end = now + timedelta(days=1)
        user_id = uuid4()
        async with factory() as db:
            db.add_all(
                [
                    # Never submitted, past due + grace -> late (G2).
                    Task(
                        title="overdue draft", owner_id=user_id,
                        assigner_id=uuid4(),
                        status=TaskStatus.DRAFT, is_deleted=False,
                        due_date=now - timedelta(days=5), grace_period_days=1,
                    ),
                    # Never submitted but within grace -> not late.
                    Task(
                        title="grace draft", owner_id=user_id,
                        assigner_id=uuid4(),
                        status=TaskStatus.DRAFT, is_deleted=False,
                        due_date=now - timedelta(days=1), grace_period_days=3,
                    ),
                    # Submitted late -> counted via is_late.
                    Task(
                        title="submitted late", owner_id=user_id,
                        assigner_id=uuid4(),
                        status=TaskStatus.COMPLETED, is_deleted=False,
                        due_date=now - timedelta(days=4), grace_period_days=0,
                        is_late=True, late_days=4,
                    ),
                    # Own daily task, overdue draft: must NOT count
                    # into timeliness (assigned tasks only, design).
                    Task(
                        title="own overdue draft", owner_id=user_id,
                        assigner_id=user_id,
                        status=TaskStatus.DRAFT, is_deleted=False,
                        due_date=now - timedelta(days=5), grace_period_days=0,
                    ),
                    # Own task wrongly flagged late: must NOT count.
                    Task(
                        title="own flagged late", owner_id=user_id,
                        assigner_id=user_id,
                        status=TaskStatus.COMPLETED, is_deleted=False,
                        due_date=now - timedelta(days=4), grace_period_days=0,
                        is_late=True, late_days=4,
                    ),
                ]
            )
            await db.commit()
        formula = SimpleNamespace(
            categories=[{"name": TIMELINESS_CATEGORY_NAME, "deductions": []}]
        )
        async with factory() as db:
            counts, _values = await _collect_deductions(
                db, SimpleNamespace(id=user_id), formula, period_start, period_end
            )
        await engine.dispose()
        assert counts[TIMELINESS_CATEGORY_NAME] == 2

    asyncio.run(scenario())
