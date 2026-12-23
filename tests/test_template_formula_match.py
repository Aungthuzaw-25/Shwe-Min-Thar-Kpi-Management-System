import inspect

from app.modules.kpi.engine import _find_fallback_formula_for_period


def test_level_normalized_and_region_optional():
    source = inspect.getsource(_find_fallback_formula_for_period)
    assert "_normalize_user_level(candidate.user_level)" in source
    assert "not candidate.region_town" in source
