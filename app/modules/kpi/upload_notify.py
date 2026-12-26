"""Notify upload/import/download permission holders on KPI import
apply (Zenn 2026-12-26). Actor excluded; SA actor masked for
non-SA recipients; identical no-op attempts are audit-only."""

from app.core.dependencies import has_effective_permission
from app.modules.notifications.models import Notification


def import_recipients(users, actor) -> list:
    return [
        u for u in users
        if u.id != actor.id
        and (
            has_effective_permission(u, "kpi.upload")
            or has_effective_permission(u, "report.export")
        )
    ]


def actor_label(actor, recipient) -> str:
    if (
        getattr(getattr(actor, "role", None), "name", "") == "Super Admin"
        and getattr(getattr(recipient, "role", None), "name", "") != "Super Admin"
    ):
        return "Super Admin"
    return f"{actor.first_name} {actor.last_name}".strip() or actor.email


async def notify_import_applied(db, users, actor, period_label, new_count, changed_count):
    for recipient in import_recipients(users, actor):
        who = actor_label(actor, recipient)
        db.add(Notification(
            user_id=recipient.id,
            title="KPI Import",
            message=(
                f"{who} uploaded KPI data for {period_label} "
                f"(new {new_count}, changed {changed_count})."
            ),
            notification_type="APPROVAL",
            channel="DASHBOARD",
            group_key=f"kpi-import-{period_label}",
        ))
