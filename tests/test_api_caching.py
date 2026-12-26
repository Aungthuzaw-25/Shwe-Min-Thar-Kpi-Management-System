from types import SimpleNamespace
from uuid import uuid4

from app.core.cache import scope_fingerprint


def _user(role):
    return SimpleNamespace(
        id=uuid4(), role=SimpleNamespace(name=role), permission_overrides=[]
    )


def test_scope_fingerprint_no_cross_role_leak():
    sa, admin, hr = _user("Super Admin"), _user("Admin"), _user("HR")
    prints = {scope_fingerprint(u) for u in (sa, admin, hr)}
    assert len(prints) == 3
    assert scope_fingerprint(sa) == scope_fingerprint(sa)
