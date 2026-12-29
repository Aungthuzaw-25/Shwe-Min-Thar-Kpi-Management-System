"""In-memory health snapshots for graphs (SA only endpoint)."""

from collections import deque
from datetime import datetime, timedelta, timezone

_SNAPSHOTS: deque = deque(maxlen=5000)


def record_snapshot(health: dict) -> None:
    now = datetime.now(timezone.utc)
    # One snapshot per minute: live poll (15s) must not flood history.
    # Status change always records immediately.
    if _SNAPSHOTS and (now - _SNAPSHOTS[-1]["checked_at"]).total_seconds() < 50:
        prev = _SNAPSHOTS[-1]["components"]
        changed = any(
            (comp.model_dump() if hasattr(comp, "model_dump") else dict(comp)).get("status")
            != (prev.get(key) or {}).get("status")
            for key, comp in health.get("components", {}).items()
        )
        if not changed:
            return
    components = health.get("components", {})
    normalized = {}
    for key, comp in components.items():
        normalized[key] = comp.model_dump() if hasattr(comp, "model_dump") else dict(comp)
    if health.get("overall"):
        normalized["overall"] = {"status": health["overall"]}
    _SNAPSHOTS.append({"checked_at": now, "components": normalized})


def clear_snapshots() -> None:
    _SNAPSHOTS.clear()


def history(component: str, range_name: str = "24h") -> dict:
    _alias = {"database": "db"}.get(component, component)
    hours = {"1h": 1, "24h": 24, "7d": 24 * 7}.get(range_name, 24)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    buckets = []
    for snap in _SNAPSHOTS:
        if snap["checked_at"] < cutoff:
            continue
        comp = snap["components"].get(_alias) or snap["components"].get(component) or {}
        buckets.append(
            {
                "bucket_start": snap["checked_at"].isoformat(),
                "status": comp.get("status", "disabled"),
                "latency_avg_ms": comp.get("latency_ms"),
                "gauges": {
                    "pool_checked_out_pct": ((snap["components"].get("db") or {}).get("details", {}).get("pool") or {}).get("checked_out_pct"),
                    "last_1h_total": ((snap["components"].get("data_flow") or {}).get("details", {}).get("last_1h") or {}).get("total"),
                    "last_24h_total": ((snap["components"].get("data_flow") or {}).get("details", {}).get("last_24h") or {}).get("total"),
                    "active_sessions": (snap["components"].get("user_activity") or {}).get("details", {}).get("active_sessions"),
                    "logins_24h": (snap["components"].get("user_activity") or {}).get("details", {}).get("logins_24h"),
                    "active_users_24h": (snap["components"].get("user_activity") or {}).get("details", {}).get("active_users_24h"),
                },
            }
        )
    return {"component": component, "range": range_name, "buckets": buckets}
