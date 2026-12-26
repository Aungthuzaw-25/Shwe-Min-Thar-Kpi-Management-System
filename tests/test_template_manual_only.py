from types import SimpleNamespace

from app.modules.kpi.upload_contract import metric_headers_for_formula


def test_only_manual_categories_in_excel():
    formula = SimpleNamespace(
        categories=[
            {"name": "Attendance", "kind": "ATTENDANCE",
             "deductions": [{"name": "Absent"}]},
            {"name": "အချိန်မီတင်ပြခြင်း", "kind": "TIMELINESS",
             "deductions": [{"name": "အချိန်မီမတင်ပြခြင်း"}]},
            {"name": "Sales", "kind": "TARGET", "evaluation_type": "TARGET"},
        ],
        scoring_rules=[
            SimpleNamespace(rule_name="Absent"),
            SimpleNamespace(rule_name="အချိန်မီမတင်ပြခြင်း"),
        ],
    )
    labels = [field.label for field in metric_headers_for_formula(formula)]
    assert "အချိန်မီမတင်ပြခြင်း" not in labels
    assert labels


def test_attendance_detail_columns_per_rule():
    formula = SimpleNamespace(
        categories=[
            {"name": "Attendance", "kind": "ATTENDANCE",
             "deductions": [{"name": "Absent"}, {"name": "Leave"},
                            {"name": "Holiday"}, {"name": "Late"}]},
        ],
        scoring_rules=[],
    )
    labels = [field.label for field in metric_headers_for_formula(formula)]
    assert labels == ["Absent", "Holiday", "Late", "Leave"] or set(labels) == {
        "Absent", "Leave", "Holiday", "Late"
    }


def test_date_and_off_day_columns():
    from app.modules.kpi.upload_contract import EMPLOYEE_HEADERS

    assert "Date" in EMPLOYEE_HEADERS
    assert "Off Day" in EMPLOYEE_HEADERS


def test_date_auto_filled_period_month():
    import inspect

    from app.modules.kpi.upload_router import _user_metadata

    assert "_single_month_label(period)" in inspect.getsource(_user_metadata)


def test_date_first_email_second_column():
    from app.modules.kpi.upload_contract import EMPLOYEE_HEADERS

    assert EMPLOYEE_HEADERS[0] == "Date"
    assert EMPLOYEE_HEADERS[1] == "Email"
