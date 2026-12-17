"""Stage 1+2 task-category tag: structured category/formula link on
the task, structured deduction-rule FK on the review."""
import asyncio
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.modules.kpi.engine import _parse_rejection_comments
from app.modules.kpi.models import KpiCategory, KPIScoringRuleItem
from app.modules.tasks.category_tag import (
    resolve_category_id,
    resolve_deduction_rule_id,
    resolve_formula_id,
)


def _session_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/tag.db")

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda sync_conn: KpiCategory.__table__.create(sync_conn)
            )
            await conn.run_sync(
                lambda sync_conn: KPIScoringRuleItem.__table__.create(sync_conn)
            )

    asyncio.run(setup())
    return async_sessionmaker(engine, expire_on_commit=False)


def test_category_id_get_or_create_is_stable(tmp_path):
    factory = _session_factory(tmp_path)

    async def run():
        async with factory() as db:
            first = await resolve_category_id(db, "Cash Handling")
            await db.commit()
            second = await resolve_category_id(db, "Cash Handling")
            assert first == second
            assert await resolve_category_id(db, "") is None

    asyncio.run(run())


def test_explicit_formula_id_outside_eligible_set_rejected(monkeypatch):
    formula_id = uuid4()

    async def fake_eligible(db, user_id):
        return []

    monkeypatch.setattr(
        "app.modules.tasks.category_tag.get_eligible_kpi_formulas_for_user",
        fake_eligible,
    )

    async def run():
        # Explicit but not eligible -> None (never tag out of scope).
        assert await resolve_formula_id(None, uuid4(), "Cash", formula_id) is None

    asyncio.run(run())


def test_explicit_formula_id_in_eligible_set_wins(monkeypatch):
    formula_id = uuid4()

    async def fake_eligible(db, user_id):
        from types import SimpleNamespace

        return [SimpleNamespace(id=formula_id, categories=[{"name": "Cash"}])]

    monkeypatch.setattr(
        "app.modules.tasks.category_tag.get_eligible_kpi_formulas_for_user",
        fake_eligible,
    )

    async def run():
        assert await resolve_formula_id(None, uuid4(), "Cash", formula_id) == formula_id

    asyncio.run(run())


def test_deduction_rule_id_resolves_by_name_and_formula(tmp_path):
    factory = _session_factory(tmp_path)
    formula_id = uuid4()

    async def run():
        async with factory() as db:
            db.add(
                KPIScoringRuleItem(
                    id=uuid4(), formula_id=formula_id,
                    category_name="Cash Handling", rule_name="Cash Shortage",
                    measure_type="count", operator=">=", target_value=1,
                    deduct_score=2,
                )
            )
            await db.commit()
            found = await resolve_deduction_rule_id(
                db, "Cash Shortage", formula_id, "Cash Handling"
            )
            assert found is not None
            assert await resolve_deduction_rule_id(db, "Nope", formula_id) is None
            assert await resolve_deduction_rule_id(db, None) is None

    asyncio.run(run())


def test_engine_prefers_fk_rule_name_over_comment():
    task_id = uuid4()
    counts, values, rejected = _parse_rejection_comments(
        [
            (task_id, "[KPI Deduction: Old Name] reason", "Cash Shortage"),
            (uuid4(), "[KPI Deduction: Legacy Rule] reason", None),
        ]
    )
    assert counts == {"Cash Shortage": 1, "Legacy Rule": 1}
    assert task_id in rejected
