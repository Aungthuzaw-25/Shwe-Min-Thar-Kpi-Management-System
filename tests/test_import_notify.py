from types import SimpleNamespace
from uuid import uuid4


def _user(role, codes):
    return SimpleNamespace(
        id=uuid4(), first_name="A", last_name="B", email="a@x",
        role=SimpleNamespace(name=role, permissions=[SimpleNamespace(code=c) for c in codes]),
        permission_overrides=[],
    )


def test_recipients_permission_holders_actor_excluded():
    from app.modules.kpi.upload_notify import actor_label, import_recipients

    actor = _user("Admin", {"kpi.upload"})
    hr = _user("HR", {"kpi.upload"})
    dept = _user("Department User", {"tasks.view"})
    assert import_recipients([actor, hr, dept], actor) == [hr]
    sa = _user("Super Admin", {"kpi.upload"})
    assert actor_label(sa, hr) == "Super Admin"
