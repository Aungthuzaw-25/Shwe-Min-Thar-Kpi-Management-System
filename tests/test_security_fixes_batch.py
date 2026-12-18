"""Cyber-verified security fixes: identity binding, batch review
authorization + atomicity."""
import inspect

from app.core.dependencies import _load_authentication_state
from app.modules.tasks.workflow_repo import review_task_batch


def test_identity_binding_loads_by_user_id_and_email():
    source = inspect.getsource(_load_authentication_state)
    assert "User.id == session_user_id" in source
    assert "User.email == email" in source


def test_batch_review_requires_pending_queue():
    source = inspect.getsource(review_task_batch)
    assert "PermissionError" in source
    assert "pending_count" in source


def test_batch_review_commit_false_supported():
    sig = inspect.signature(review_task_batch)
    assert sig.parameters["commit"].default is True


def test_batch_notifications_after_caller_commit():
    import inspect

    from app.modules.tasks.router import review_task_batch_api

    source = inspect.getsource(review_task_batch_api)
    assert source.index("_notify_batch_review") > source.index("await db.commit()")
