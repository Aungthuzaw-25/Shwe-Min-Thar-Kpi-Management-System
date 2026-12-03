"""KPI Settings toggles — Super Admin only (Phase 1).

Two ON/OFF toggles under System Settings, mirroring the
``audit_retention_years`` precedent
(``app/modules/system/audit_log_retention.py``):

- Toggle A ``kpi.allow_custom_period_upload`` — ON = template upload
  accepts custom (non-full-month) periods, but ONLY when the period
  sits inside ONE calendar month (the upload gate enforces the scope
  guard; see ``app/modules/kpi/upload_router.py``).
- Toggle B ``kpi.system_attendance_enabled`` — RESERVED for Phase 2
  (system-calculated attendance). Its normalize + reader ship now so
  the Frontend can already flip it, but NOTHING reads it yet — no
  attendance behaviour anywhere in this branch.

Contract (both keys):
- Value ``{"enabled": bool}`` — a dict, never a bare boolean (the
  settings schemas require ``value: dict[str, Any]``).
- Default OFF. A missing row means OFF; an invalid stored value is
  logged and treated as OFF — a configuration mistake must never
  silently turn a toggle ON.
- Flips go through the generic settings endpoints (POST creates the
  row on first flip, PUT updates it), gated by
  ``system.settings.edit`` and audit-logged like any other setting.
  No migration, no seed rows: rows appear on first SA save.
"""

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.system import SystemSetting

logger = logging.getLogger(__name__)

KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY = "kpi.allow_custom_period_upload"
KPI_SYSTEM_ATTENDANCE_ENABLED_KEY = "kpi.system_attendance_enabled"
KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_DESCRIPTION = (
    "Allow template upload for custom (non-full-month) periods."
)
KPI_SYSTEM_ATTENDANCE_ENABLED_DESCRIPTION = (
    "System-calculated attendance (Phase 2 — reserved, no behavior yet)."
)


def _normalize_kpi_toggle(value: dict, *, key_name: str) -> dict:
    if not isinstance(value, dict) or set(value) != {"enabled"}:
        raise ValueError(f"{key_name} must contain only enabled.")
    enabled = value["enabled"]
    if not isinstance(enabled, bool):
        raise ValueError(f"{key_name} enabled must be a boolean.")
    return {"enabled": enabled}


def normalize_kpi_allow_custom_period_upload(value: dict) -> dict:
    return _normalize_kpi_toggle(
        value, key_name=KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY
    )


def normalize_kpi_system_attendance_enabled(value: dict) -> dict:
    return _normalize_kpi_toggle(
        value, key_name=KPI_SYSTEM_ATTENDANCE_ENABLED_KEY
    )


async def _get_kpi_toggle(
    db: AsyncSession, key: str, normalize
) -> bool:
    setting = (
        await db.execute(
            select(SystemSetting).where(SystemSetting.key == key)
        )
    ).scalar_one_or_none()
    if setting is None:
        return False
    try:
        return normalize(setting.value)["enabled"]
    except ValueError:
        logger.warning(
            "Stored %s value is invalid (%r); treating it as False (OFF).",
            key,
            setting.value,
        )
        return False


async def get_kpi_allow_custom_period_upload(db: AsyncSession) -> bool:
    """Toggle A: template upload accepts custom periods in one month."""
    return await _get_kpi_toggle(
        db,
        KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
        normalize_kpi_allow_custom_period_upload,
    )


async def get_kpi_system_attendance_enabled(db: AsyncSession) -> bool:
    """Toggle B (Phase 2, RESERVED): no caller reads it yet."""
    return await _get_kpi_toggle(
        db,
        KPI_SYSTEM_ATTENDANCE_ENABLED_KEY,
        normalize_kpi_system_attendance_enabled,
    )
