import inspect

from app.modules.auth.profile_router import _validate_new_password
from app.modules.auth.router import password_policy


def test_profile_change_uses_configured_policy():
    source = inspect.getsource(_validate_new_password)
    assert "get_password_policy" in source
    assert "10 <=" not in source


def test_policy_endpoint_exists():
    assert "minimum_length" in inspect.getsource(password_policy)
