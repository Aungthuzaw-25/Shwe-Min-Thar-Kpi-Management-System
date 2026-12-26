"""Dedupe Batch B matrix: single helpers, behavior unchanged."""
from types import SimpleNamespace

from app.core.normalize import (
    is_global_scope,
    is_super_admin,
    normalize_key,
    normalize_level,
)
from app.modules.kpi.category_service import _normalized_level, _normalized_name
from app.modules.kpi.engine_helpers import standardize_key
from app.modules.kpi.upload_contract import normalize_header
from app.modules.users.employment_history import normalize_level as eh_level


def test_level_matrix():
    cases = {"L0": "L0", "l1": "L1", "Level 2": "L2", " LEVEL 0 ": "L0",
             "L3": None, "": None, None: None, "Manager": None}
    for raw, expected in cases.items():
        assert normalize_level(raw) == expected
        assert eh_level(raw) == expected
    assert _normalized_level("Level 1") == "L1"
    assert _normalized_level("L2") == "L2"


def test_name_matrix():
    for raw in ["Cash Handling", "  cash   handling ", "CASH HANDLING"]:
        assert normalize_key(raw) == "cash handling"
        assert standardize_key(raw) == "cash handling"
        assert normalize_header(raw) == "cash handling"
        assert _normalized_name(raw) == "cash handling"
    assert normalize_key(None) == ""


def test_role_helpers():
    sa = SimpleNamespace(role=SimpleNamespace(name="Super Admin"))
    hr = SimpleNamespace(role=SimpleNamespace(name="HR"))
    admin = SimpleNamespace(role=SimpleNamespace(name="Admin"))
    assert is_super_admin(sa) and not is_super_admin(admin)
    assert is_global_scope(sa) and is_global_scope(hr)
    assert is_global_scope(admin)  # Admin global (Zenn 2026-12-26)


def test_category_service_level_keeps_l_prefix():
    from app.modules.kpi.category_service import _normalized_level

    assert _normalized_level("L2") == "L2"
    assert _normalized_level("Level 2") == "L2"
