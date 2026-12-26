import inspect

from app.core.password_policy import get_password_policy


def test_settings_value_exact_no_floor():
    assert "max(8" not in inspect.getsource(get_password_policy)
