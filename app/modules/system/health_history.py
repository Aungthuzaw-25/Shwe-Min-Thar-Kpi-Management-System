"""In-memory health snapshots for graphs (SA only endpoint)."""

from collections import deque
from datetime import datetime, timedelta, timezone

_SNAPSHOTS: deque = deque(maxlen=5000)


def record_snapshot(health: dict) -> None:
    _SNAPSHOTS.append(
        {"checked_at": datetime.now(timezone.utc), "components": health.get("components", {})}
    )


def history(component: str, range_name: str = "24h") -> dict:
    hours = {"1h": 1, "24h": 24, "7d": 24 * 7}.get(range_name, 24)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    buckets = []
    for snap in _SNAPSHOTS:
        if snap["checked_at"] < cutoff:
            continue
        comp = snap["components"].get(component) or {}
        buckets.append(
            {
                "bucket_start": snap["checked_at"].isoformat(),
                "status": comp.get("status", "disabled"),
                "latency_avg_ms": comp.get("latency_ms"),
            }
        )
    return {"component": component, "range": range_name, "buckets": buckets}
