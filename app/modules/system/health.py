"""System health checks (Feature Stage 2 — System Health page).

One endpoint, seven components, all read-only and cheap (EXISTS /
LIMIT probes; COUNTs only where an exact number is displayed).
Follows the Database design in
``~/workspace/your_files/agent-docs/database/system-health-design.md``:
no new tables, a 10-second server cache, Super Admin only, and
``HEALTH_CHECK`` rows in ``system_event_logs`` only when a
component's status changes (or, while it stays broken, at most
once an hour) so the 1,000-row System Logs cap is never flooded
by polling.

Statuses: OK < WARNING < FAIL. DISABLED (MinIO/Redis turned
off) never affects the overall status.
"""

import asyncio
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import inspect as sa_inspect

from app.core.config import settings
from app.database.connection import engine
from app.models.system import LogLevel
from app.services.system_log_service import record_system_log

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 10
LOG_REPEAT_SECONDS = 3600

OK = "OK"
WARNING = "WARNING"
FAIL = "FAIL"
DISABLED = "DISABLED"

_SEVERITY = {OK: 0, WARNING: 1, FAIL: 2}

_CACHE: dict = {"at": 0.0, "payload": None}
_LAST_HEALTH_LOG: dict[str, tuple[str, float]] = {}

_MIGRATION_REVISION_RE = re.compile(r'^revision\s*=\s*"([^"]+)"', re.M)
_MIGRATION_DOWN_RE = re.compile(r'^down_revision\s*=\s*(?:"([^"]+)"|None|\(([^)]*)\))', re.M)


def _now_naive() -> datetime:
    """Stored datetimes are naive UTC; window math must match them."""
    return datetime.now(UTC).replace(tzinfo=None)


def _as_utc_iso(value) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


def _component(status, message, details=None, latency_ms=None, issue=None):
    result = {
        "status": status,
        "message": message,
        "details": details or {},
    }
    if latency_ms is not None:
        result["latency_ms"] = latency_ms
    if issue is not None:
        result["_issue"] = issue
    return result


def _worst(*statuses: str) -> str:
    return max(statuses, key=lambda s: _SEVERITY.get(s, 0))


# ----------------------------------------------------------------------
# DB head (code side) — parsed from the migration files, cached
# ----------------------------------------------------------------------

def _code_migration_heads() -> set[str] | None:
    try:
        versions_dir = Path(__file__).resolve().parents[3] / "migrations" / "versions"
        revisions: dict[str, list[str]] = {}
        for path in versions_dir.glob("*.py"):
            text_content = path.read_text()
            match = _MIGRATION_REVISION_RE.search(text_content)
            if not match:
                continue
            down_match = _MIGRATION_DOWN_RE.search(text_content)
            downs: list[str] = []
            if down_match:
                if down_match.group(1):
                    downs = [down_match.group(1)]
                elif down_match.group(2):
                    downs = re.findall(r'"([^"]+)"', down_match.group(2))
            revisions[match.group(1)] = downs
        used = {down for downs in revisions.values() for down in downs}
        return {rev for rev in revisions if rev not in used} or None
    except Exception:
        logger.exception("Could not read migration heads from disk.")
        return None


_CODE_HEADS: set[str] | None = None
_CODE_HEADS_LOADED = False


def _get_code_heads() -> set[str] | None:
    global _CODE_HEADS, _CODE_HEADS_LOADED
    if not _CODE_HEADS_LOADED:
        _CODE_HEADS = _code_migration_heads()
        _CODE_HEADS_LOADED = True
    return _CODE_HEADS


async def _check_db(
    db: AsyncSession,
    *,
    latency_ms: int | None = None,
    pool_snapshot: dict | None = None,
) -> dict:
    # When the caller already measured the SELECT 1 latency on the request
    # session (collect_system_health does this before the fan-out), use it:
    # a probe timed inside the concurrent gather measures queue wait
    # behind the other checks, not database latency — under a loaded VM
    # that wait crossed the 1000ms FAIL line and flipped the whole
    # payload to FAIL (QA freeze gate, 2026-11-13).
    if latency_ms is None:
        started = time.monotonic()
        try:
            await db.execute(text("SELECT 1"))
        except Exception:
            logger.exception("System health: database connection failed.")
            return _component(
                FAIL,
                "The database could not be reached.",
                {"connection": "failed"},
                issue=("db_connection", "unreachable", "reachable"),
            )
        latency_ms = int((time.monotonic() - started) * 1000)
    # When latency_ms was supplied, reachability was already proven by
    # the caller's probe on the same engine moments earlier — no second
    # SELECT 1 (the perf golden test pins the health statement count).

    db_version = None
    try:
        db_version = (
            await db.execute(text("SELECT version_num FROM alembic_version"))
        ).scalar_one_or_none()
    except Exception:
        await db.rollback()
        db_version = None

    code_heads = _get_code_heads()
    head_match = None
    if db_version is not None and code_heads:
        head_match = db_version in code_heads

    # The pool reading, when the caller already took it: the snapshot
    # must come from BEFORE the health fan-out (collect_system_health
    # takes it on the route session, like the latency probe above).
    # Reading the pool inside this check counts the fan-out's own seven
    # sessions plus the route session, so the pool looks >=80% full even
    # at rest and FAILs at >=100% under any normal page load — the
    # check was measuring itself. Callers without a snapshot keep the
    # old inline reading.
    pool_info = pool_snapshot
    pool_pct = pool_info["checked_out_pct"] if pool_info else None
    if pool_snapshot is None:
        pool_info = None
        pool_pct = None
        try:
            pool = engine.pool
            checked_out = pool.checkedout()
            size = pool.size()
            if size:
                pool_pct = round(checked_out * 100 / size)
                pool_info = {
                    "checked_out": checked_out,
                    "size": size,
                    "checked_out_pct": pool_pct,
                }
        except Exception:
            pool_info = None

    status = OK
    message = "The database is responding normally."
    issue = None
    if latency_ms > 1000:
        status, message = FAIL, "The database is responding very slowly."
        issue = ("db_latency_ms", latency_ms, "<= 1000 ms")
    elif latency_ms >= 200:
        status, message = WARNING, "The database is responding slowly."
        issue = ("db_latency_ms", latency_ms, "< 200 ms")
    if head_match is False and status != FAIL:
        status, message = WARNING, "The database version does not match the latest update yet."
        issue = ("migration_head_match", db_version, "code head")
    if pool_pct is not None and pool_pct >= 100:
        status, message = FAIL, "The database connection pool is full."
        issue = ("pool_checked_out_pct", pool_pct, "< 100%")
    elif pool_pct is not None and pool_pct >= 80 and status == OK:
        status, message = WARNING, "The database connection pool is almost full."
        issue = ("pool_checked_out_pct", pool_pct, "< 80%")

    return _component(
        status,
        message,
        {
            "migration_head_match": head_match,
            "db_version": db_version,
            "pool": pool_info,
        },
        latency_ms=latency_ms,
        issue=issue,
    )


async def _table_columns(db: AsyncSession, table: str) -> set[str] | None:
    """Column names via the inspector (works on Postgres and SQLite)."""
    try:
        def _cols(sync_conn):
            return {c["name"] for c in sa_inspect(sync_conn).get_columns(table)}

        return await db.run_sync(_cols)
    except Exception:
        await db.rollback()
        return None


async def _check_data_integrity(db: AsyncSession) -> dict:
    from app.modules.kpi.models import KPIPeriod, KPIRecord
    from app.modules.tasks.models.task import Task

    failed: list[str] = []
    skipped: list[str] = []

    record_cols = await _table_columns(db, KPIRecord.__tablename__)
    if record_cols is not None and "employee_name" in record_cols:
        found = await db.execute(
            select(KPIRecord.id).where(
                KPIRecord.user_id.is_(None),
                KPIRecord.employee_name.is_(None),
            ).limit(1)
        )
        if found.scalar_one_or_none() is not None:
            failed.append("departed_records_missing_name")
    else:
        skipped.append("departed_records_missing_name")

    task_cols = await _table_columns(db, Task.__tablename__)
    if task_cols is not None and "owner_name" in task_cols:
        found = await db.execute(
            select(Task.id).where(
                Task.owner_id.is_(None),
                Task.owner_name.is_(None),
            ).limit(1)
        )
        if found.scalar_one_or_none() is not None:
            failed.append("departed_tasks_missing_owner")
    else:
        skipped.append("departed_tasks_missing_owner")

    found = await db.execute(
        select(KPIPeriod.id).where(
            KPIPeriod.start_date > KPIPeriod.end_date
        ).limit(1)
    )
    if found.scalar_one_or_none() is not None:
        failed.append("invalid_period_dates")

    if failed:
        return _component(
            FAIL,
            "Some saved records are missing the information they should carry.",
            {"failed_probes": failed, "skipped_probes": skipped},
            issue=("failed_probes", failed, "[]"),
        )
    return _component(
        OK,
        "Saved records look complete.",
        {"failed_probes": [], "skipped_probes": skipped},
    )


async def _check_data_flow(db: AsyncSession, now: datetime) -> dict:
    from app.modules.auth.models import LoginHistory
    from app.modules.kpi.models import KPIRecord
    from app.modules.tasks.models.submission_batch import SubmissionBatch
    from app.modules.tasks.models.task import Task
    from app.models.audit_log import AuditLog

    # F8 (2026-11-06): the nine counts below are independent (four
    # models x two windows + the login count), so they run
    # concurrently on separate sessions instead of nine waves. Same
    # queries, same dicts — only execution order changed.
    from app.modules.kpi.parallel import gather_on_sessions

    async def _count_one(session: AsyncSession, model, since: datetime) -> int:
        return (
            await session.execute(
                select(func.count()).select_from(model).where(
                    model.created_at >= since
                )
            )
        ).scalar() or 0

    async def _logins_job(session: AsyncSession) -> int:
        return (
            await session.execute(
                select(func.count()).select_from(LoginHistory).where(
                    LoginHistory.is_success.is_(True),
                    LoginHistory.attempted_at >= now - timedelta(hours=24),
                )
            )
        ).scalar() or 0

    _models = (
        ("kpi_records", KPIRecord),
        ("tasks", Task),
        ("submission_batches", SubmissionBatch),
        ("audit_logs", AuditLog),
    )
    _jobs = [
        (lambda s, m=model, t=since: _count_one(s, m, t))
        for since in (now - timedelta(hours=1), now - timedelta(hours=24))
        for _, model in _models
    ]
    _jobs.append(_logins_job)
    _counts_result = await gather_on_sessions(db, _jobs)
    last_1h = {
        name: _counts_result[i] for i, (name, _) in enumerate(_models)
    }
    last_1h["total"] = sum(last_1h.values())
    last_24h = {
        name: _counts_result[4 + i] for i, (name, _) in enumerate(_models)
    }
    last_24h["total"] = sum(last_24h.values())
    successful_logins_24h = _counts_result[8]

    if last_24h["total"] == 0 and successful_logins_24h > 0:
        return _component(
            WARNING,
            "People signed in during the last day, but no new work was saved.",
            {"last_1h": last_1h, "last_24h": last_24h},
            issue=("flow_24h_total", 0, "> 0 when people are signing in"),
        )
    return _component(
        OK,
        "New work is flowing in normally.",
        {"last_1h": last_1h, "last_24h": last_24h},
    )


async def _check_security(
    db: AsyncSession, now: datetime, active_sessions: int
) -> dict:
    from app.modules.auth.models import LoginHistory, UnlockRequest
    from app.modules.users.models import User

    failed_logins_1h = (
        await db.execute(
            select(func.count()).select_from(LoginHistory).where(
                LoginHistory.is_success.is_(False),
                LoginHistory.attempted_at >= now - timedelta(hours=1),
            )
        )
    ).scalar() or 0
    locked_accounts = (
        await db.execute(
            select(func.count()).select_from(User).where(
                (User.is_locked.is_(True)) | (User.locked_until > now)
            )
        )
    ).scalar() or 0
    pending_unlocks = (
        await db.execute(
            select(func.count()).select_from(UnlockRequest).where(
                UnlockRequest.status == "PENDING"
            )
        )
    ).scalar() or 0

    checks = []
    if failed_logins_1h >= 50:
        checks.append((FAIL, "failed_logins_1h", failed_logins_1h, "< 50"))
    elif failed_logins_1h >= 10:
        checks.append((WARNING, "failed_logins_1h", failed_logins_1h, "< 10"))
    if locked_accounts >= 5:
        checks.append((FAIL, "locked_accounts", locked_accounts, "< 5"))
    elif locked_accounts >= 1:
        checks.append((WARNING, "locked_accounts", locked_accounts, "0"))
    if pending_unlocks >= 3:
        checks.append((FAIL, "pending_unlocks", pending_unlocks, "< 3"))
    elif pending_unlocks >= 1:
        checks.append((WARNING, "pending_unlocks", pending_unlocks, "0"))

    if checks:
        worst = max(checks, key=lambda c: _SEVERITY[c[0]])
        status, check, value, threshold = worst
        if status == FAIL:
            message = "Unusual sign-in activity needs attention right away."
        else:
            message = "Some sign-in activity needs a look."
        issue = (check, value, threshold)
    else:
        status, message, issue = OK, "Sign-in activity looks normal.", None

    return _component(
        status,
        message,
        {
            "failed_logins_1h": failed_logins_1h,
            "locked_accounts": locked_accounts,
            "pending_unlocks": pending_unlocks,
            "active_sessions": active_sessions,
        },
        issue=issue,
    )


async def _check_user_activity(
    db: AsyncSession, now: datetime, active_sessions: int
) -> dict:
    from app.modules.auth.models import LoginHistory

    logins_24h = (
        await db.execute(
            select(func.count()).select_from(LoginHistory).where(
                LoginHistory.is_success.is_(True),
                LoginHistory.attempted_at >= now - timedelta(hours=24),
            )
        )
    ).scalar() or 0
    active_users_24h = (
        await db.execute(
            select(func.count(func.distinct(LoginHistory.user_id))).where(
                LoginHistory.is_success.is_(True),
                LoginHistory.attempted_at >= now - timedelta(hours=24),
            )
        )
    ).scalar() or 0
    last_login = (
        await db.execute(
            select(func.max(LoginHistory.attempted_at)).where(
                LoginHistory.is_success.is_(True)
            )
        )
    ).scalar_one_or_none()

    if last_login is None or last_login < now - timedelta(days=7):
        return _component(
            WARNING,
            "Nobody has signed in successfully for over a week.",
            {
                "active_sessions": active_sessions,
                "logins_24h": logins_24h,
                "active_users_24h": active_users_24h,
                "last_login_at": _as_utc_iso(last_login),
            },
            issue=("last_login_at", _as_utc_iso(last_login), "within 7 days"),
        )
    return _component(
        OK,
        "People are using the system.",
        {
            "active_sessions": active_sessions,
            "logins_24h": logins_24h,
            "active_users_24h": active_users_24h,
            "last_login_at": _as_utc_iso(last_login),
        },
    )


async def _check_minio() -> dict:
    if not settings.USE_S3:
        return _component(
            DISABLED,
            "File storage is turned off in settings.",
            {"bucket": settings.S3_BUCKET_NAME, "probe": "disabled"},
        )
    if not all((settings.S3_ENDPOINT, settings.S3_ACCESS_KEY, settings.S3_SECRET_KEY)):
        return _component(
            FAIL,
            "File storage is turned on but its connection details are missing.",
            {"bucket": settings.S3_BUCKET_NAME, "probe": "not_configured"},
            issue=("minio_configured", False, True),
        )

    import boto3
    from botocore.config import Config as BotoConfig

    def _probe() -> tuple[str, int | None, str | None]:
        started = time.monotonic()
        key = f"health/probe-{int(time.time())}.txt"
        client = boto3.client(
            "s3",
            endpoint_url=settings.S3_ENDPOINT,
            aws_access_key_id=settings.S3_ACCESS_KEY,
            aws_secret_access_key=settings.S3_SECRET_KEY,
            config=BotoConfig(connect_timeout=3, read_timeout=5, retries={"max_attempts": 1}),
        )
        try:
            client.head_bucket(Bucket=settings.S3_BUCKET_NAME)
        except Exception:
            return FAIL, None, "head_failed"
        try:
            client.put_object(Bucket=settings.S3_BUCKET_NAME, Key=key, Body=b"ok")
            client.get_object(Bucket=settings.S3_BUCKET_NAME, Key=key)
            latency_ms = int((time.monotonic() - started) * 1000)
            if latency_ms >= 2000:
                return WARNING, latency_ms, "slow"
            return OK, latency_ms, "ok"
        except Exception:
            return WARNING, None, "probe_failed"
        finally:
            try:
                client.delete_object(Bucket=settings.S3_BUCKET_NAME, Key=key)
            except Exception:
                pass

    try:
        status, latency_ms, probe = await asyncio.to_thread(_probe)
    except Exception:
        logger.exception("System health: MinIO probe crashed.")
        return _component(
            FAIL,
            "File storage could not be reached.",
            {"bucket": settings.S3_BUCKET_NAME, "probe": "failed"},
            issue=("minio_head", "failed", "ok"),
        )
    messages = {
        OK: "File storage is responding normally.",
        WARNING: "File storage is responding, but slowly or unreliably.",
        FAIL: "File storage could not be reached.",
    }
    issue = None
    if status == WARNING:
        issue = ("minio_probe", probe, "ok in under 2 seconds")
    elif status == FAIL:
        issue = ("minio_head", probe, "ok")
    return _component(
        status,
        messages[status],
        {"bucket": settings.S3_BUCKET_NAME, "probe": probe},
        latency_ms=latency_ms,
        issue=issue,
    )


async def _check_redis() -> dict:
    if not settings.REDIS_URL:
        return _component(
            DISABLED,
            "The cache is not configured, so the system runs without it.",
            {"probe": "disabled"},
        )
    from redis.asyncio import from_url as redis_from_url

    started = time.monotonic()
    client = None
    try:
        client = redis_from_url(
            settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2
        )
        await client.ping()
    except Exception:
        return _component(
            FAIL,
            "The cache could not be reached.",
            {"probe": "failed"},
            issue=("redis_ping", "failed", "PONG"),
        )
    finally:
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass
    latency_ms = int((time.monotonic() - started) * 1000)
    if latency_ms >= 200:
        return _component(
            WARNING,
            "The cache is responding slowly.",
            {"probe": "ok"},
            latency_ms=latency_ms,
            issue=("redis_latency_ms", latency_ms, "< 200 ms"),
        )
    if latency_ms >= 50:
        return _component(
            WARNING,
            "The cache is responding a little slowly.",
            {"probe": "ok"},
            latency_ms=latency_ms,
            issue=("redis_latency_ms", latency_ms, "< 50 ms"),
        )
    return _component(
        OK,
        "The cache is responding normally.",
        {"probe": "ok"},
        latency_ms=latency_ms,
    )


# ----------------------------------------------------------------------
# Collection, cache, and status-change-only logging
# ----------------------------------------------------------------------

def reset_health_cache() -> None:
    _CACHE["at"] = 0.0
    _CACHE["payload"] = None


def reset_health_log_state() -> None:
    _LAST_HEALTH_LOG.clear()


# Plain business names for the seven health components, as the
# System Health page shows them (MinIO/Redis qualified so a reader
# knows which service the row is about).
_HEALTH_PLAIN_NAMES = {
    "db": "Database",
    "data_integrity": "Saved records",
    "data_flow": "Data flow",
    "security": "Sign-in activity",
    "user_activity": "User activity",
    "minio": "File storage (MinIO)",
    "redis": "Cache (Redis)",
}

_THRESHOLD_NUMBER_RE = re.compile(r"(\d+)\s*(ms|%)?")


def _value_limit_suffix(value, threshold, unit: str) -> str:
    """' (111 ms, limit 50 ms)' / ' (85%, limit 80%)' — empty when the
    threshold carries no usable number, or the limit is 0."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return ""
    if not isinstance(threshold, str):
        return ""
    match = _THRESHOLD_NUMBER_RE.search(threshold)
    if not match:
        return ""
    limit = int(match.group(1))
    if limit == 0:
        return ""
    suffix_unit = match.group(2) or unit
    gap = " " if suffix_unit == "ms" else ""
    return f" ({value}{gap}{suffix_unit}, limit {limit}{gap}{suffix_unit})"


def _limit_only_suffix(threshold, unit: str) -> str:
    """' (limit 10)' — for reasons that already state the value."""
    if not isinstance(threshold, str):
        return ""
    match = _THRESHOLD_NUMBER_RE.search(threshold)
    if not match:
        return ""
    limit = int(match.group(1))
    if limit == 0:
        return ""
    suffix_unit = match.group(2) or unit
    gap = " " if suffix_unit == "ms" else ""
    return f" (limit {limit}{gap}{suffix_unit})"


def _health_log_message(name: str, component: dict) -> str:
    """Plain 'System health: ...' message for a HEALTH_CHECK log row.

    WARNING/FAIL rows name the component, the check, and the value vs
    threshold where they exist, so the System Logs MESSAGE column says
    what is wrong without opening DETAILS. OK rows keep their existing
    'back to normal' sentence. The read path (plain_message_for)
    passes any message starting with 'System health:' through
    unchanged, so these rows display exactly as written here.
    """
    status = component["status"]
    if status == OK:
        return f"System health: {name.replace('_', ' ')} is back to normal."
    plain = _HEALTH_PLAIN_NAMES.get(name, name.replace("_", " "))
    issue = component.get("_issue")
    check, value, threshold = issue if issue else ("overall", None, None)
    if check == "db_connection":
        reason, suffix = "could not be reached", ""
    elif check == "db_latency_ms":
        reason = (
            "is responding very slowly"
            if status == FAIL
            else "is responding slowly"
        )
        suffix = _value_limit_suffix(value, threshold, "ms")
    elif check == "migration_head_match":
        reason, suffix = "is not on the latest update yet", ""
    elif check == "pool_checked_out_pct":
        if isinstance(value, (int, float)) and value >= 100:
            reason, suffix = "connection pool is full", f" ({value}% in use)"
        else:
            reason = "connection pool is almost full"
            suffix = _value_limit_suffix(value, threshold, "%")
    elif check == "failed_probes":
        reason, suffix = "are missing the information they should carry", ""
    elif check == "flow_24h_total":
        reason, suffix = (
            "has no new work saved in the last day even though people signed in",
            "",
        )
    elif check == "failed_logins_1h":
        reason = f"has {value} failed sign-ins in the last hour"
        suffix = _limit_only_suffix(threshold, "")
    elif check == "locked_accounts":
        reason = f"has {value} locked account{'s' if value != 1 else ''}"
        suffix = _limit_only_suffix(threshold, "")
    elif check == "pending_unlocks":
        reason = f"has {value} unlock request{'s' if value != 1 else ''} waiting"
        suffix = _limit_only_suffix(threshold, "")
    elif check == "last_login_at":
        reason, suffix = "has had no successful sign-in for over a week", ""
    elif check == "minio_configured":
        reason, suffix = "is turned on but its connection details are missing", ""
    elif check == "minio_head":
        reason, suffix = "could not be reached", ""
    elif check == "minio_probe":
        if value == "slow":
            reason = "is responding slowly or unreliably"
            latency = component.get("latency_ms")
            suffix = (
                f" ({latency} ms, should be under 2000 ms)"
                if isinstance(latency, int)
                else ""
            )
        else:
            reason, suffix = "could not be checked reliably", ""
    elif check == "redis_ping":
        reason, suffix = "could not be reached", ""
    elif check == "redis_latency_ms":
        reason = (
            "is responding slowly"
            if threshold == "< 200 ms"
            else "is responding a little slowly"
        )
        suffix = _value_limit_suffix(value, threshold, "ms")
    else:
        # Unknown check — fall back to the dashboard message with its
        # leading article stripped, so the component is still named.
        reason = (component.get("message") or "needs attention").rstrip(".")
        if reason.lower().startswith("the "):
            reason = reason[4:]
        reason = reason[:1].lower() + reason[1:]
        suffix = ""
    return f"System health: {plain} {reason}{suffix}."


async def _log_status_changes(payload: dict) -> None:
    now_mono = time.monotonic()
    for name, component in payload["components"].items():
        status = component["status"]
        if status == DISABLED:
            # Turned off is not a failure — nothing to log, ever.
            continue
        previous = _LAST_HEALTH_LOG.get(name)
        changed = previous is None or previous[0] != status
        stale = (
            previous is not None
            and status in (WARNING, FAIL)
            and now_mono - previous[1] >= LOG_REPEAT_SECONDS
        )
        if status == OK and not (previous and previous[0] != OK):
            if previous is None:
                _LAST_HEALTH_LOG[name] = (OK, now_mono)
            continue
        if not changed and not stale:
            continue
        level = (
            LogLevel.ERROR if status == FAIL
            else LogLevel.WARNING if status == WARNING
            else LogLevel.INFO
        )
        message = _health_log_message(name, component)
        issue = component.get("_issue")
        details = {
            "component": name,
            "status": status,
            "check": issue[0] if issue else "overall",
            "value": issue[1] if issue else None,
            "threshold": issue[2] if issue else None,
        }
        try:
            await record_system_log(level, "HEALTH_CHECK", message, details)
        except Exception:
            logger.exception("System health: could not write HEALTH_CHECK log.")
        _LAST_HEALTH_LOG[name] = (status, now_mono)


async def collect_system_health(db: AsyncSession) -> dict:
    """Full health payload, cached for 10 seconds (fresh checks log
    status changes; cached answers do not re-log)."""
    now_mono = time.monotonic()
    if (
        _CACHE["payload"] is not None
        and now_mono - _CACHE["at"] < CACHE_TTL_SECONDS
    ):
        return _CACHE["payload"]

    from app.modules.auth.models import AuthSession

    now = _now_naive()
    active_sessions = (
        await db.execute(
            select(func.count()).select_from(AuthSession).where(
                AuthSession.expires_at > now
            )
        )
    ).scalar() or 0

    # Measure DB latency on the request session BEFORE the concurrent
    # fan-out: inside the gather the seven checks share one connection
    # (one pool in production), so a probe timed there measures queue
    # wait, not database latency.
    try:
        _started = time.monotonic()
        await db.execute(text("SELECT 1"))
        db_latency_ms: int | None = int((time.monotonic() - _started) * 1000)
    except Exception:
        # _check_db re-probes on its own session and reports unreachable.
        db_latency_ms = None

    # Pool snapshot BEFORE the fan-out (see _check_db): the seven
    # checks run on separate sessions, so a reading taken inside the
    # gather counts those sessions as load. In-memory read, no SQL.
    pool_snapshot = None
    try:
        _pool = engine.pool
        _checked_out = _pool.checkedout()
        _size = _pool.size()
        if _size:
            pool_snapshot = {
                "checked_out": _checked_out,
                "size": _size,
                "checked_out_pct": round(_checked_out * 100 / _size),
            }
    except Exception:
        pool_snapshot = None

    # F8 (2026-11-06): the seven components are independent, so they
    # run concurrently on separate sessions instead of one wave each.
    # Same checks, same payload — only execution order changed. The
    # 10s in-process cache below is untouched.
    from app.modules.kpi.parallel import gather_on_sessions

    names = [
        "db",
        "data_integrity",
        "data_flow",
        "security",
        "user_activity",
        "minio",
        "redis",
    ]
    results = await gather_on_sessions(
        db,
        [
            lambda s: _check_db(
                s, latency_ms=db_latency_ms, pool_snapshot=pool_snapshot
            ),
            lambda s: _check_data_integrity(s),
            lambda s: _check_data_flow(s, now),
            lambda s: _check_security(s, now, active_sessions),
            lambda s: _check_user_activity(s, now, active_sessions),
            lambda s: _check_minio(),
            lambda s: _check_redis(),
        ],
    )
    components = dict(zip(names, results))
    from app.modules.system.scheduler_liveness import load_shared_runs, scheduler_status

    try:
        await load_shared_runs(db)
    except Exception:
        pass
    _sched = scheduler_status()
    components["scheduler"] = {
        "status": _sched["status"],
        "message": _sched["detail"],
        "details": {
            "jobs": [
                {
                    "job": job,
                    "display": job,
                    "status": "FAIL" if job in _sched.get("stale", []) else "OK",
                    "last_run_at": at,
                }
                for job, at in _sched["jobs"].items()
            ]
        },
    }
    live = [c["status"] for c in components.values() if c["status"] != DISABLED]
    payload = {
        "overall": _worst(*live) if live else OK,
        "checked_at": datetime.now(UTC).isoformat(),
        "components": {
            name: {k: v for k, v in comp.items() if not k.startswith("_")}
            for name, comp in components.items()
        },
    }
    await _log_status_changes(
        {"components": components, "overall": payload["overall"]}
    )
    _CACHE["at"] = now_mono
    _CACHE["payload"] = payload
    return payload
