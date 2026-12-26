from types import SimpleNamespace

from app.modules.kpi.engine import _formula_matches_employment


def test_region_mismatch_not_blocking():
    candidate = SimpleNamespace(user_level="L2", region_town="YGN",
                                position_id=None, position_name="CASHIER")
    employment = SimpleNamespace(position_id=None, position_name="Cashier")
    user = SimpleNamespace(region_town="Taunggyi")
    assert _formula_matches_employment(candidate, employment, user, "L2")
