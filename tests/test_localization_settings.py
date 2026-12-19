import asyncio
from datetime import datetime

from app.core.timezone import format_date_localized, get_localization


class _Result:
    def scalars(self):
        return self

    def first(self):
        return type("S", (), {"value": {"timezone": "UTC", "date_format": "YYYY-MM-DD"}})()


class _DB:
    async def execute(self, stmt):
        return _Result()


def test_localization_from_settings():
    loc = asyncio.run(get_localization(_DB()))
    assert loc == {"timezone": "UTC", "date_format": "YYYY-MM-DD"}
    assert format_date_localized(datetime(2026, 12, 31, 20, 0), loc) == "2026-12-31"
