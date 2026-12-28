"""Duplicate/update preview for KPI import (Zenn 2026-12-26).

Classify incoming manual values against existing period records:
NEW / IDENTICAL (already filled) / CHANGED (old -> new).
Apply requires explicit confirm with the preview hash; a stale
hash (data changed since preview) is rejected server-side.
"""

import hashlib
import json


def classify_rows(incoming: dict, existing: dict) -> dict:
    """incoming/existing: {email: {field: value}}."""
    new_rows, identical, changed = [], [], []
    for email, fields in incoming.items():
        old = existing.get(email)
        if old is None:
            new_rows.append({"email": email, "values": fields})
        elif all(old.get(f) == v for f, v in fields.items()):
            identical.append({"email": email, "values": fields})
        else:
            diffs = [
                {"email": email, "field": f, "old": old.get(f), "new": v}
                for f, v in fields.items()
                if old.get(f) != v
            ]
            changed.extend(diffs)
    return {"new": new_rows, "identical": identical, "changed": changed}


def preview_hash(period_id: str, incoming: dict, existing: dict) -> str:
    payload = json.dumps(
        {"period": period_id, "in": incoming, "ex": existing},
        sort_keys=True, default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()
