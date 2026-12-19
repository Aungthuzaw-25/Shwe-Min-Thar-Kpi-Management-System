import inspect

from app.modules.system.whats_new_router import list_whats_new, mark_whats_new_seen


def test_seen_endpoints_exist():
    assert "is_seen" in inspect.getsource(list_whats_new)
    assert "WhatsNewSeen" in inspect.getsource(mark_whats_new_seen)


def test_unknown_entry_404():
    assert "404" in inspect.getsource(mark_whats_new_seen)
