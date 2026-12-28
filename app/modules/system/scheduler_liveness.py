"""Scheduler liveness: last-run per job, OK->FAIL notify throttle."""

from datetime import datetime, timezone

_LAST_RUN: dict[str, datetime] = {}
_LAST_NOTIFY: dict[str, datetime] = {}
_PREV_STATUS: dict[str, str] = {}


def record_run(job_id: str) -> None:
    _LAST_RUN[job_id] = datetime.now(timezone.utc)


def last_runs() -> dict[str, str]:
    return {k: v.isoformat() for k, v in _LAST_RUN.items()}


def scheduler_status(stale_after_seconds: int = 3600) -> dict:
    now = datetime.now(timezone.utc)
    if not _LAST_RUN:
        return {"status": "DISABLED", "detail": "No scheduler job has run yet.", "jobs": {}, "stale": []}
    stale = [
        job for job, at in _LAST_RUN.items()
        if (now - at).total_seconds() > stale_after_seconds
    ]
    return {
        "status": "FAIL" if stale else "OK",
        "detail": f"Stale jobs: {', '.join(stale)}" if stale else "Scheduler jobs running.",
        "jobs": last_runs(),
        "stale": stale,
    }


def should_notify(component: str, status: str, throttle_seconds: int = 3600) -> bool:
    prev = _PREV_STATUS.get(component)
    _PREV_STATUS[component] = status
    if prev == "ok" and status == "fail":
        now = datetime.now(timezone.utc)
        last = _LAST_NOTIFY.get(component)
        if last and (now - last).total_seconds() < throttle_seconds:
            return False
        _LAST_NOTIFY[component] = now
        return True
    return False
