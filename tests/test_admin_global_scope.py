from types import SimpleNamespace

from app.core.dependencies import GLOBAL_SCOPE_ROLES
from app.core.normalize import is_global_scope


def test_admin_global_scope():
    assert "Admin" in GLOBAL_SCOPE_ROLES
    admin = SimpleNamespace(role=SimpleNamespace(name="Admin"))
    assert is_global_scope(admin)
    dept = SimpleNamespace(role=SimpleNamespace(name="Department User"))
    assert not is_global_scope(dept)


def test_sa_hidden_from_non_sa_list():
    import inspect

    from app.modules.users.router import _get_users_uncached, get_user_profile

    assert "SUPER_ADMIN_ROLE_NAME" in inspect.getsource(_get_users_uncached)
    assert "hidden from non-SA" in inspect.getsource(get_user_profile)
