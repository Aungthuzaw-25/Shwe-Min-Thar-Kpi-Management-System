"""Upload simplification Backend: kind validation + fixed columns."""
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.modules.kpi.schemas import KPICategoryConfig
from app.modules.kpi.upload_contract import metric_headers_for_formula


def _formula(categories):
    return SimpleNamespace(categories=categories, scoring_rules=[])


def test_kind_defaults_custom_and_target_validation():
    cat = KPICategoryConfig(name="Cash", weight=0.5)
    assert cat.kind == "CUSTOM"
    with pytest.raises(ValidationError):
        KPICategoryConfig(name="Sales", weight=0.5, kind="TARGET")
    ok = KPICategoryConfig(
        name="Sales", weight=0.5, kind="TARGET", evaluation_type="TARGET"
    )
    assert ok.kind == "TARGET"


def test_fixed_columns_for_kind_formula():
    formula = _formula([
        {"name": "ရုံးတက်ရောက်မှု", "kind": "ATTENDANCE",
         "deductions": [{"name": "Absent Days"}]},
        {"name": "စည်းကမ်း", "kind": "DISCIPLINE",
         "deductions": [{"name": "Violations"}]},
        {"name": "Sales", "kind": "TARGET", "evaluation_type": "TARGET"},
        {"name": "အချိန်မှီမတင်ပြခြင်း", "kind": "TIMELINESS", "deductions": []},
    ])
    headers = metric_headers_for_formula(formula)
    # Attendance detail per deduction rule (Zenn 2026-12-26).
    assert {h.label for h in headers} == {
        "Absent Days", "Violations", "Target Actual",
    }
    assert {h.key for h in headers} == {"absent days", "violations", "sales"}


def test_legacy_for_custom_rules_and_multi_kind():
    custom = _formula([
        {"name": "Cash", "kind": "CUSTOM",
         "deductions": [{"name": "Cash Shortage"}]},
    ])
    # Legacy path: no fixed labels (scoring_rules empty -> no headers,
    # but crucially not the fixed mapping).
    assert all(
        h.label not in {"Attendance", "Target Actual"}
        for h in metric_headers_for_formula(custom)
    )
    multi = _formula([
        {"name": "A", "kind": "TARGET", "evaluation_type": "TARGET"},
        {"name": "B", "kind": "TARGET", "evaluation_type": "TARGET"},
    ])
    labels = {h.label for h in metric_headers_for_formula(multi)}
    assert labels == {"A", "B"}


def test_task_picker_excludes_excel_and_auto_kinds():
    from app.modules.kpi.category_service import _formula_categories

    formula = _formula([
        {"name": "Cash Handling", "kind": "CUSTOM"},
        {"name": "Legacy No Kind"},
        {"name": "ရုံးတက်ရောက်မှု", "kind": "ATTENDANCE"},
        {"name": "စည်းကမ်း", "kind": "DISCIPLINE"},
        {"name": "Sales", "kind": "TARGET", "evaluation_type": "TARGET"},
        {"name": "အချိန်မှီမတင်ပြခြင်း", "kind": "TIMELINESS"},
    ])
    assert _formula_categories(formula) == {"Cash Handling", "Legacy No Kind"}
