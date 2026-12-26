"""Granular permissions Stage 1+2: split codes, parent fallback,
defaults reproduce today's access exactly."""
from types import SimpleNamespace

from app.core.dependencies import PERMISSION_PARENTS, has_effective_permission
from app.database.seed import PERMISSION_CATALOG, ROLE_DEFAULTS


def _user(role_name, codes, overrides=()):
    return SimpleNamespace(
        role=SimpleNamespace(
            name=role_name,
            permissions=[SimpleNamespace(code=c) for c in codes],
        ),
        permission_overrides=[
            SimpleNamespace(
                permission=SimpleNamespace(code=code),
                allowed=allowed,
                scope="ALL",
                department_id=None,
            )
            for code, allowed in overrides
        ],
        user_departments=[],
    )


def test_parent_grant_satisfies_child():
    user = _user("Admin", {"kpi.create", "kpi.edit"})
    for child in PERMISSION_PARENTS:
        assert has_effective_permission(user, child) is True


def test_child_grant_alone_is_granular():
    user = _user("Admin", {"kpi.upload"})
    assert has_effective_permission(user, "kpi.upload") is True
    assert has_effective_permission(user, "kpi.formula.create") is False


def test_child_deny_beats_parent_allow():
    user = _user("Admin", {"kpi.create"}, overrides=[("kpi.upload", False)])
    assert has_effective_permission(user, "kpi.upload") is False
    assert has_effective_permission(user, "kpi.formula.create") is True


def test_parent_deny_beats_child_role_grant():
    user = _user("Admin", {"kpi.upload"}, overrides=[("kpi.create", False)])
    assert has_effective_permission(user, "kpi.upload") is False


def test_defaults_reproduce_current_access():
    catalog = {code for code, _ in PERMISSION_CATALOG}
    for child, parent in PERMISSION_PARENTS.items():
        assert child in catalog
        for role, codes in ROLE_DEFAULTS.items():
            # Child granted exactly where the parent was granted
            # (SA/Admin hold parents; HR/Dept User hold neither).
            if parent in codes:
                assert child in codes, (role, child)
            elif role == "HR" and child == "kpi.upload":
                pass  # HR upload open by default (Zenn 2026-12-26)
            else:
                assert child not in codes, (role, child)
