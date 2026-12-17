"""Over-achievement notices: score stays capped, humans get told.

When a finalized calculation finds a TARGET category whose uncapped
ratio exceeds 1, every active Super Admin + Admin gets one DASHBOARD
notice (never email) for that period + employee + category. The
notice is sent once per triple: a later recalculation of the same
period re-checks the existing notification rows (group_key) and
skips what was already sent.
"""

import hashlib
import logging
from uuid import UUID

from fastapi import BackgroundTasks
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.kpi.engine_helpers import standardize_key
from app.modules.notifications.models import Notification
from app.modules.notifications.repo import create_notification
from app.modules.notifications.service import NotificationService
from app.modules.users.models import Role, User

logger = logging.getLogger(__name__)

NOTIFICATION_TYPE = "OVERACHIEVEMENT"
RECIPIENT_ROLE_NAMES = ("Super Admin", "Admin")


def _fmt_number(value: float) -> str:
    return f"{float(value):g}"


def build_overachievement_message(employee_name: str, entry: dict) -> str:
    """Burmese message carrying every field the dispatch requires,
    plus the one line that the excess is NOT in the score."""
    category = entry.get("category", "")
    target = _fmt_number(entry.get("target_value"))
    actual = _fmt_number(entry.get("actual_value"))
    pct = _fmt_number(entry.get("exceeded_pct"))
    message = (
        f"{employee_name} ရဲ့ {category} မှာ target {target} ကို "
        f"actual {actual} နဲ့ ကျော်သွားတယ် ({pct}% ပို)။ "
        "Score ထဲမှာ ပိုတာ မပါဘူး — bonus က လူကိုယ်တိုင် ဆုံးဖြတ်ရမှာ။"
    )
    if entry.get("actual_zero"):
        message += " (မှတ်ချက်: actual က 0 ဖြစ်တယ်။)"
    return message


def overachievement_group_key(
    employee_id: UUID,
    period_type,
    period_start,
    std_category_name: str,
) -> str:
    """Dedup key for one period + employee + category, under the
    100-char group_key limit. The recipient check scopes it per
    admin, so the key itself need not carry the recipient. The
    short hash suffix keeps long categories that share a 20-char
    prefix from colliding."""
    period_label = getattr(period_type, "value", str(period_type))
    start_label = period_start.strftime("%Y%m%d%H%M")
    suffix = hashlib.sha1(std_category_name.encode()).hexdigest()[:6]
    key = (
        f"kpi-over:{employee_id}:{period_label}:{start_label}:"
        f"{std_category_name[:20]}:{suffix}"
    )
    return key[:100]


async def _load_recipients(db: AsyncSession) -> list:
    return (
        await db.execute(
            select(User)
            .join(Role, Role.id == User.role_id)
            .where(
                Role.name.in_(RECIPIENT_ROLE_NAMES),
                User.is_active.is_(True),
                User.is_deleted.is_(False),
            )
        )
    ).scalars().all()


async def notify_overachievements(
    db: AsyncSession,
    *,
    employee_id: UUID,
    employee_name: str,
    period_type,
    period_start,
    exceedances: list[dict],
    notifier=NotificationService.trigger_notification,
    recipients=None,
    existing_keys: set[tuple[UUID, str]] | None = None,
) -> list[dict]:
    """Send DASHBOARD notices for exceeded categories, once each.

    Returns the notices that were actually sent (empty when nothing
    exceeded, or when every notice already exists). Failures to
    notify one recipient never block the others; they are logged.

    recipients / existing_keys are the flush's preloaded batch inputs
    (M5): when omitted this call loads recipients itself and checks
    each notice with its own dedup SELECT, exactly as before.
    """
    exceeded = [entry for entry in exceedances if entry.get("exceeded")]
    if not exceeded:
        return []
    if recipients is None:
        recipients = await _load_recipients(db)
    sent = []
    for entry in exceeded:
        group_key = overachievement_group_key(
            employee_id,
            period_type,
            period_start,
            standardize_key(entry.get("category", "")),
        )
        title = f"KPI target ကျော်သွားတယ် — {employee_name}"
        message = build_overachievement_message(employee_name, entry)
        for recipient in recipients:
            if existing_keys is not None:
                if (recipient.id, group_key) in existing_keys:
                    continue
            else:
                existing = (
                    await db.execute(
                        select(Notification.id).where(
                            Notification.user_id == recipient.id,
                            Notification.group_key == group_key,
                            Notification.is_deleted.is_(False),
                        )
                    )
                ).scalars().first()
                if existing is not None:
                    continue
            try:
                await notifier(
                    user_id=recipient.id,
                    title=title,
                    message=message,
                    notification_type=NOTIFICATION_TYPE,
                    background_tasks=BackgroundTasks(),
                    channel="DASHBOARD",
                    group_key=group_key,
                )
                sent.append({"recipient_id": recipient.id, "group_key": group_key})
            except Exception:
                logger.exception(
                    "Failed to send over-achievement notice to %s", recipient.id
                )
    return sent


async def flush_pending_notifications(
    db: AsyncSession,
    pending: list[dict],
    *,
    notifier=NotificationService.trigger_notification,
) -> list[dict]:
    """Send notices deferred by commit=False calculations, after
    the owning transaction committed. Each pending item carries
    plain data (no ORM objects), so it survives the outer commit.
    A failure on one item is logged and never blocks the rest.

    M5: the flush loads recipients ONCE and dedups with ONE
    (user_id, group_key) IN-query for the whole batch, instead of
    re-querying recipients per item and one dedup SELECT per
    notice. With the default notifier the notices are also written
    on this session with ONE commit at the end (the old path opened
    a fresh session + commit per notice via trigger_notification —
    ~3 RTTs each). A custom notifier (tests) keeps the old
    per-notice path, still with the preloaded recipients + dedup
    set. Trade-off, documented: a mid-flush DB error rolls back
    this batch's uncommitted notices (the old path had already
    committed the earlier ones); the failure is logged and the
    flush continues with the next item.
    """
    if not pending:
        return []
    recipients = await _load_recipients(db)
    pairs: set[tuple[UUID, str]] = set()
    planned: list[dict] = []
    for item in pending:
        for entry in item.get("exceedances") or []:
            if not entry.get("exceeded"):
                continue
            group_key = overachievement_group_key(
                item["employee_id"],
                item["period_type"],
                item["period_start"],
                standardize_key(entry.get("category", "")),
            )
            title = f"KPI target ကျော်သွားတယ် — {item['employee_name']}"
            message = build_overachievement_message(item["employee_name"], entry)
            for recipient in recipients:
                pairs.add((recipient.id, group_key))
                planned.append(
                    {
                        "recipient_id": recipient.id,
                        "group_key": group_key,
                        "title": title,
                        "message": message,
                    }
                )
    existing_keys: set[tuple[UUID, str]] = set()
    if pairs:
        rows = (
            await db.execute(
                select(Notification.user_id, Notification.group_key).where(
                    tuple_(Notification.user_id, Notification.group_key).in_(pairs),
                    Notification.is_deleted.is_(False),
                )
            )
        ).all()
        existing_keys = {(user_id, group_key) for user_id, group_key in rows}
    sent: list[dict] = []
    seen_sent: set[tuple[UUID, str]] = set()
    if notifier is NotificationService.trigger_notification:
        for notice in planned:
            key = (notice["recipient_id"], notice["group_key"])
            if key in existing_keys or key in seen_sent:
                continue
            try:
                await create_notification(
                    db,
                    {
                        "user_id": notice["recipient_id"],
                        "title": notice["title"],
                        "message": notice["message"],
                        "notification_type": NOTIFICATION_TYPE,
                        "channel": "DASHBOARD",
                        "group_key": notice["group_key"],
                    },
                    commit=False,
                )
            except Exception:
                logger.exception(
                    "Failed to send over-achievement notice to %s",
                    notice["recipient_id"],
                )
                continue
            seen_sent.add(key)
            sent.append(
                {"recipient_id": notice["recipient_id"], "group_key": notice["group_key"]}
            )
        if sent:
            await db.commit()
        return sent
    for item in pending:
        try:
            sent.extend(
                await notify_overachievements(
                    db,
                    employee_id=item["employee_id"],
                    employee_name=item["employee_name"],
                    period_type=item["period_type"],
                    period_start=item["period_start"],
                    exceedances=item["exceedances"],
                    notifier=notifier,
                    recipients=recipients,
                    existing_keys=existing_keys,
                )
            )
        except Exception:
            logger.exception("Failed to flush pending over-achievement notice")
    return sent
