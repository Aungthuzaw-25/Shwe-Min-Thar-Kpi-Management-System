"""Single normalization + role-check helpers (dedupe Batch B).

Before this module, level normalization lived in ~36 places, role
checks in ~55, and name normalization had four variants — the class
of bug behind the timeliness မီ/မှီ miss. Everything routes here now;
behavior is unchanged (matrix-tested).
"""
import re

SUPER_ADMIN_ROLE = "Super Admin"
GLOBAL_SCOPE_ROLES = {"Super Admin", "Admin", "HR"}


def normalize_level(value) -> str | None:
    """'Level 1' / 'l1' / 'L1' -> 'L1'; anything else -> None."""
    normalized = str(value or "").strip().upper().replace("LEVEL ", "L")
    return normalized if normalized in {"L0", "L1", "L2"} else None


def normalize_key(value) -> str:
    """Name matching key: strip, collapse whitespace, casefold."""
    if not value:
        return ""
    return re.sub(r"\s+", " ", str(value).strip().casefold())


def role_name(user) -> str | None:
    role = getattr(user, "role", None)
    return getattr(role, "name", None)


def is_super_admin(user) -> bool:
    return role_name(user) == SUPER_ADMIN_ROLE


def is_global_scope(user) -> bool:
    return role_name(user) in GLOBAL_SCOPE_ROLES
