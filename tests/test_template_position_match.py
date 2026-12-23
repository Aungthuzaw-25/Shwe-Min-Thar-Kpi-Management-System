from types import SimpleNamespace
from uuid import uuid4

from app.modules.kpi.engine import _formula_matches_employment


def _candidate(**kw):
    base = dict(user_level="Level 2", region_town="YGN",
                position_id=None, position_name="CASHIER")
    base.update(kw)
    return SimpleNamespace(**base)


def test_cashier_case_and_level():
    employment = SimpleNamespace(position_id=uuid4(), position_name="Cashier")
    user = SimpleNamespace(region_town="YGN")
    assert _formula_matches_employment(_candidate(), employment, user, "L2")


def test_region_less_formula_matches():
    employment = SimpleNamespace(position_id=None, position_name="Cashier")
    user = SimpleNamespace(region_town="YGN")
    assert _formula_matches_employment(
        _candidate(region_town=None), employment, user, "L2"
    )
