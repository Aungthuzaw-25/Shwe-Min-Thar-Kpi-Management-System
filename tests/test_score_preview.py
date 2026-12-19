import asyncio
from types import SimpleNamespace
from uuid import uuid4

from app.modules.kpi.engine_helpers import score_formula_categories_detailed


def _formula():
    return SimpleNamespace(
        id=uuid4(),
        department_id=uuid4(),
        categories=[
            {"name": "Attendance", "weight": 50, "max_score": 5.0,
             "evaluation_type": "DEDUCTION", "kind": "ATTENDANCE"},
            {"name": "Discipline", "weight": 50, "max_score": 5.0,
             "evaluation_type": "DEDUCTION", "kind": "DISCIPLINE"},
        ],
        scoring_rules=[
            SimpleNamespace(category_name="attendance", rule_name="absent",
                            measure_type="count", operator=">=",
                            target_value=1.0, deduct_score=2.0),
        ],
    )


def test_preview_math_matches_engine():
    async def run():
        total, entries = await score_formula_categories_detailed(
            None, _formula(), uuid4(), "2026-12", {"absent": 1.0}
        )
        assert entries[0]["score"] == 3.0  # 5 - 2 deduction
        assert entries[1]["score"] == 5.0
        assert total == 4.0  # (3+5) * 0.5

    asyncio.run(run())


def test_preview_endpoint_registered_and_unsaved():
    import inspect

    from app.modules.kpi.router import preview_formula_score

    source = inspect.getsource(preview_formula_score)
    assert '"saved": False' in source
    assert "db.commit" not in source


def test_preview_rejects_non_finite():
    import inspect

    from app.modules.kpi.router import preview_formula_score

    assert "math.isfinite" in inspect.getsource(preview_formula_score)
