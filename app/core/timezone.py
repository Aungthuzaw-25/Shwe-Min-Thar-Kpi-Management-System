from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.core.config import settings


def get_application_timezone() -> ZoneInfo:
    try:
        return ZoneInfo(settings.TIMEZONE)
    except KeyError as exc:
        raise ValueError(f"Invalid TIMEZONE setting: {settings.TIMEZONE}") from exc


APPLICATION_TIMEZONE = get_application_timezone()


def utc_now_naive() -> datetime:
    """Return UTC without tzinfo for the existing database DateTime columns."""
    return datetime.now(UTC).replace(tzinfo=None)


def as_application_time(value: datetime) -> datetime:
    """Interpret legacy naive timestamps as UTC and display them in app time."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(APPLICATION_TIMEZONE)

ALLOWED_TIMEZONES = ("Asia/Yangon", "UTC", "Asia/Bangkok")
ALLOWED_DATE_FORMATS = ("DD-MM-YYYY", "MM-DD-YYYY", "YYYY-MM-DD")
DATE_FORMAT_STRFTIME = {
    "DD-MM-YYYY": "%d-%m-%Y",
    "MM-DD-YYYY": "%m-%d-%Y",
    "YYYY-MM-DD": "%Y-%m-%d",
}


async def get_localization(db) -> dict:
    """Configured timezone + date format from general settings.

    Defaults Asia/Yangon + DD-MM-YYYY; invalid stored values fall
    back to defaults. This makes the System Settings fields real.
    """
    from sqlalchemy import select

    from app.models.system import SystemSetting

    timezone_name, date_format = "Asia/Yangon", "DD-MM-YYYY"
    try:
        result = await db.execute(
            select(SystemSetting).where(SystemSetting.key == "general")
        )
        setting = result.scalars().first()
        value = getattr(setting, "value", None)
        if isinstance(value, dict):
            if value.get("timezone") in ALLOWED_TIMEZONES:
                timezone_name = value["timezone"]
            if value.get("date_format") in ALLOWED_DATE_FORMATS:
                date_format = value["date_format"]
    except Exception:
        pass
    return {"timezone": timezone_name, "date_format": date_format}


def format_date_localized(value: datetime, localization: dict) -> str:
    tz = ZoneInfo(localization["timezone"])
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(tz).strftime(
        DATE_FORMAT_STRFTIME[localization["date_format"]]
    )
