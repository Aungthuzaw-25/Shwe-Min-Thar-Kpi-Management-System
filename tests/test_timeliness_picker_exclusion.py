from types import SimpleNamespace

from app.modules.kpi.category_service import _formula_categories


def _formula(categories):
    return SimpleNamespace(categories=categories)


def test_legacy_kindless_timeliness_excluded():
    names = _formula_categories(_formula([
        {"name": "အချိန်မီတင်ပြခြင်း"},
        {"name": "အချိန်မှီမတင်ပြခြင်း"},
        {"name": "Cash Handling"},
    ]))
    assert names == {"Cash Handling"}


def test_kind_tagged_excluded_and_custom_kept():
    names = _formula_categories(_formula([
        {"name": "Attendance", "kind": "ATTENDANCE"},
        {"name": "Quality", "kind": "CUSTOM"},
    ]))
    assert names == {"Quality"}
