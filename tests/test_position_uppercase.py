import inspect

from app.modules.kpi.upload_router import _user_metadata


def test_template_position_uppercase():
    assert ".upper()" in inspect.getsource(_user_metadata)
