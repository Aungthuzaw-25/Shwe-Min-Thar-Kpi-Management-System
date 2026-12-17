"""Per-task bulk decision: schema validation + endpoint wiring."""
import pytest
from pydantic import ValidationError

from app.modules.tasks.schemas import ReviewBatchRequest


def test_reject_item_carries_rule_and_reason():
    payload = ReviewBatchRequest(items=[
        {"task_id": "00000000-0000-4000-8000-000000000001",
         "action": "APPROVED"},
        {"task_id": "00000000-0000-4000-8000-000000000002",
         "action": "REJECTED", "comments": "wrong file",
         "deduction_rule": "Cash Shortage"},
    ])
    assert payload.items[1].deduction_rule == "Cash Shortage"


def test_empty_batch_rejected():
    with pytest.raises(ValidationError):
        ReviewBatchRequest(items=[])


def test_endpoint_registered():
    from app.modules.tasks.router import router

    paths = {route.path for route in router.routes}
    assert "/review-batch" in paths


def test_batch_id_collected_only_after_success():
    import inspect

    from app.modules.tasks.router import review_batch_per_task

    source = inspect.getsource(review_batch_per_task)
    assert source.index("batch_ids.add") > source.index("review_task_l1")
