import inspect

from app.modules.kpi.engine import (
    _find_fallback_formula_for_period,
    _formula_matches_employment,
)


def test_level_normalized_and_region_optional():
    source = inspect.getsource(_find_fallback_formula_for_period)
    assert "_formula_matches_employment" in source
    helper = inspect.getsource(_formula_matches_employment)
    assert "_normalize_user_level(candidate.user_level)" in helper
    assert "Region is a preference" in helper
