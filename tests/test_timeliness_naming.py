from app.modules.kpi.schemas import (
    TIMELINESS_CATEGORY_NAME,
    TIMELINESS_DEDUCTION_RULE_NAME,
    _is_timeliness_category_name,
)


def test_names_and_old_data_matching():
    assert TIMELINESS_CATEGORY_NAME == "အချိန်မီတင်ပြခြင်း"
    assert TIMELINESS_DEDUCTION_RULE_NAME == "အချိန်မီမတင်ပြခြင်း"
    assert _is_timeliness_category_name("အချိန်မှီမတင်ပြခြင်း")
    assert _is_timeliness_category_name("အချိန်မီတင်ပြခြင်း")


def test_auto_add_and_due_date_deduction():
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    from uuid import uuid4

    from app.modules.kpi.schemas import KPICategoryConfig, _normalize_timeliness_category
    from app.modules.tasks.service import apply_late_flag

    out = _normalize_timeliness_category(
        [KPICategoryConfig(name="Attendance", weight=1.0, max_score=5)]
    )
    timeliness = [c for c in out if c.name == "အချိန်မီတင်ပြခြင်း"]
    assert timeliness and timeliness[0].weight >= 0.01
    assert timeliness[0].deductions[0].name == "အချိန်မီမတင်ပြခြင်း"

    task = SimpleNamespace(
        assigner_id=uuid4(), owner_id=uuid4(),
        due_date=datetime.now(UTC) - timedelta(days=2),
        grace_period_days=0, is_late=False, late_days=0,
    )
    apply_late_flag(task)
    assert task.is_late is True
