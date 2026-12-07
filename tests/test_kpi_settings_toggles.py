"""KPI Settings toggles — Phase 1 (design §5, all 12 cases).

- Toggle A ``kpi.allow_custom_period_upload``: custom-period upload
  gate lift with the one-calendar-month scope guard.
- Toggle B ``kpi.system_attendance_enabled``: RESERVED — normalize +
  reader ship, nothing reads it yet.
"""

import asyncio
import logging
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.timezone import APPLICATION_TIMEZONE
from app.database.connection import Base
from app.models.system import SystemSetting
from app.modules.kpi.models import KPIPeriod, KPIPeriodStatus
from app.modules.kpi.upload_router import (
    UploadValidationError,
    _assert_importable_period,
    _resolve_period,
    _single_month_label,
    list_import_periods,
)
from app.modules.system import kpi_settings
from app.modules.system import router as system_router
from app.modules.system.kpi_settings import (
    KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
    KPI_SYSTEM_ATTENDANCE_ENABLED_KEY,
    get_kpi_allow_custom_period_upload,
    get_kpi_system_attendance_enabled,
    normalize_kpi_allow_custom_period_upload,
    normalize_kpi_system_attendance_enabled,
)
from app.modules.system.router import (
    _sanitize_setting_value,
    create_new_setting,
    update_existing_setting,
)
from app.modules.system.schemas import SystemSettingCreate, SystemSettingUpdate

YGN = APPLICATION_TIMEZONE


def _sa_user():
    return SimpleNamespace(
        id=uuid4(),
        role=SimpleNamespace(name="Super Admin", permissions=[]),
        permission_overrides=[],
    )


def _admin_user():
    return SimpleNamespace(
        id=uuid4(),
        role=SimpleNamespace(name="Admin", permissions=[]),
        permission_overrides=[],
    )


class FakeAuditDB:
    def __init__(self):
        self.audit_entries = []

    def add(self, entry):
        self.audit_entries.append(entry)

    async def commit(self):
        return None


def _sqlite_factory(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'kpi-settings.sqlite'}"
    )
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _make_tables(engine, tables):
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync_connection: Base.metadata.create_all(
                sync_connection, tables=tables
            )
        )


def _run(coro):
    return asyncio.run(coro)


# --- Part A: normalize + readers (cases 1, 2, 5) -----------------------


def test_missing_row_means_both_off(tmp_path):
    async def run():
        engine, factory = _sqlite_factory(tmp_path)
        try:
            await _make_tables(engine, [SystemSetting.__table__])
            async with factory() as db:
                assert await get_kpi_allow_custom_period_upload(db) is False
                assert await get_kpi_system_attendance_enabled(db) is False
        finally:
            await engine.dispose()

    _run(run())


def test_enabled_true_reads_true(tmp_path):
    async def run():
        engine, factory = _sqlite_factory(tmp_path)
        try:
            await _make_tables(engine, [SystemSetting.__table__])
            async with factory() as db:
                db.add(SystemSetting(
                    key=KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
                    value={"enabled": True},
                ))
                db.add(SystemSetting(
                    key=KPI_SYSTEM_ATTENDANCE_ENABLED_KEY,
                    value={"enabled": True},
                ))
                await db.commit()
            async with factory() as db:
                assert await get_kpi_allow_custom_period_upload(db) is True
                assert await get_kpi_system_attendance_enabled(db) is True
        finally:
            await engine.dispose()

    _run(run())


def test_invalid_stored_value_fails_safe_off_with_warning(tmp_path, caplog):
    async def run():
        engine, factory = _sqlite_factory(tmp_path)
        try:
            await _make_tables(engine, [SystemSetting.__table__])
            async with factory() as db:
                db.add(SystemSetting(
                    key=KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
                    value={"enabled": "yes"},
                ))
                await db.commit()
            async with factory() as db:
                with caplog.at_level(
                    logging.WARNING,
                    logger="app.modules.system.kpi_settings",
                ):
                    assert await get_kpi_allow_custom_period_upload(db) is False
        finally:
            await engine.dispose()

    _run(run())
    assert "invalid" in caplog.text
    assert "treating it as False" in caplog.text


def test_normalize_rejects_non_boolean_and_extra_fields():
    for bad in ({"enabled": 1}, {"enabled": 0}, {"enabled": "yes"}):
        with pytest.raises(ValueError):
            normalize_kpi_allow_custom_period_upload(bad)
        with pytest.raises(ValueError):
            normalize_kpi_system_attendance_enabled(bad)
    for bad in ({"enabled": True, "extra": 1}, {"other": True}, {}, []):
        with pytest.raises(ValueError):
            normalize_kpi_allow_custom_period_upload(bad)
    assert normalize_kpi_allow_custom_period_upload({"enabled": True}) == {
        "enabled": True
    }
    assert normalize_kpi_system_attendance_enabled({"enabled": False}) == {
        "enabled": False
    }


# --- Part B: sanitize gate (cases 3, 4) --------------------------------


def test_sanitize_rejects_bad_toggle_values_with_422():
    for key in (
        KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
        KPI_SYSTEM_ATTENDANCE_ENABLED_KEY,
        "KPI.ALLOW_CUSTOM_PERIOD_UPLOAD",
    ):
        for bad in (
            {"enabled": 1},
            {"enabled": "yes"},
            {"enabled": True, "extra": 1},
        ):
            with pytest.raises(HTTPException) as exc_info:
                _sanitize_setting_value(key, bad)
            assert exc_info.value.status_code == 422
    assert _sanitize_setting_value(
        KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY, {"enabled": True}
    ) == {"enabled": True}


# --- Part C: endpoint flips (cases 6, 7, 12) ---------------------------


@pytest.mark.asyncio
async def test_first_flip_creates_row_and_audits_from_default_off(monkeypatch):
    db = FakeAuditDB()

    async def find_setting(_db, _key):
        return None

    async def create_setting(_db, payload):
        return SimpleNamespace(
            id=uuid4(), key=payload.key, value=payload.value
        )

    monkeypatch.setattr(system_router.repo, "get_setting_by_key", find_setting)
    monkeypatch.setattr(system_router.repo, "create_setting", create_setting)
    created = await create_new_setting(
        SystemSettingCreate(
            key=KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
            value={"enabled": True},
            description=kpi_settings.KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_DESCRIPTION,
        ),
        db,
        _sa_user(),
    )
    assert created.value == {"enabled": True}
    assert len(db.audit_entries) == 1
    entry = db.audit_entries[0]
    assert entry.action == "UPDATE"
    assert entry.table_name == "system_settings"
    assert entry.old_value == {
        "key": KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
        "value": {"enabled": False},
    }
    assert entry.new_value == {
        "key": KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
        "value": {"enabled": True},
    }


@pytest.mark.asyncio
async def test_later_flip_audits_old_to_new(monkeypatch):
    setting = SimpleNamespace(
        id=uuid4(),
        key=KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
        value={"enabled": False},
    )
    db = FakeAuditDB()

    async def find_setting(_db, _key):
        return setting

    async def update_setting(_db, _setting, payload):
        _setting.value = payload.value
        return _setting

    monkeypatch.setattr(system_router.repo, "get_setting_by_key", find_setting)
    monkeypatch.setattr(system_router.repo, "update_setting", update_setting)
    updated = await update_existing_setting(
        KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
        SystemSettingUpdate(value={"enabled": True}),
        db,
        _sa_user(),
    )
    assert updated.value == {"enabled": True}
    assert len(db.audit_entries) == 1
    assert db.audit_entries[0].old_value["value"] == {"enabled": False}
    assert db.audit_entries[0].new_value["value"] == {"enabled": True}


@pytest.mark.asyncio
async def test_non_sa_flip_is_forbidden(monkeypatch):
    async def find_setting(_db, _key):
        return None

    monkeypatch.setattr(system_router.repo, "get_setting_by_key", find_setting)
    with pytest.raises(HTTPException) as exc_info:
        await create_new_setting(
            SystemSettingCreate(
                key=KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
                value={"enabled": True},
            ),
            FakeAuditDB(),
            _admin_user(),
        )
    assert exc_info.value.status_code == 403


# --- Part D: upload gate (cases 8, 9, 10, 11) ---------------------------


def _custom_period(label, start, end):
    return KPIPeriod(
        label=label,
        start_date=start,
        end_date=end,
        status=KPIPeriodStatus.OPEN,
        is_deleted=False,
    )


def _naive_utc(ygn_dt):
    """Store datetimes the way the upload worlds do: naive UTC.

    SQLite strips tzinfo, and the app reads naive values back as UTC —
    an aware Yangon value stored directly would come back shifted
    +7h and fail the full-month equality check.
    """
    from datetime import UTC

    return ygn_dt.astimezone(UTC).replace(tzinfo=None)


def _world(tmp_path, toggle_a=None, toggle_b=None):
    """SQLite world: settings rows + three OPEN periods."""
    engine, factory = _sqlite_factory(tmp_path)

    async def setup():
        await _make_tables(
            engine, [SystemSetting.__table__, KPIPeriod.__table__]
        )
        async with factory() as db:
            if toggle_a is not None:
                db.add(SystemSetting(
                    key=KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
                    value={"enabled": toggle_a},
                ))
            if toggle_b is not None:
                db.add(SystemSetting(
                    key=KPI_SYSTEM_ATTENDANCE_ENABLED_KEY,
                    value={"enabled": toggle_b},
                ))
            db.add(_custom_period(
                "Custom 21-30 Nov 2026",
                _naive_utc(datetime(2026, 11, 21, tzinfo=YGN)),
                _naive_utc(datetime(2026, 12, 1, tzinfo=YGN)),
            ))
            db.add(_custom_period(
                "Spanning 21 Nov-10 Dec 2026",
                _naive_utc(datetime(2026, 11, 21, tzinfo=YGN)),
                _naive_utc(datetime(2026, 12, 10, 14, 30, tzinfo=YGN)),
            ))
            db.add(_custom_period(
                "Full November 2026",
                _naive_utc(datetime(2026, 11, 1, tzinfo=YGN)),
                _naive_utc(datetime(2026, 12, 1, tzinfo=YGN)),
            ))
            await db.commit()

    _run(setup())
    return engine, factory


def _periods(factory):
    async def run():
        async with factory() as db:
            from sqlalchemy import select

            rows = (
                await db.execute(
                    select(KPIPeriod).order_by(KPIPeriod.label)
                )
            ).scalars().all()
            return {row.label: row for row in rows}

    return _run(run())


def _list_periods(factory):
    async def run():
        async with factory() as db:
            return await list_import_periods(db, _sa_user())

    return _run(run())


def _resolve(factory, period_id):
    async def run():
        async with factory() as db:
            return await _resolve_period(
                db, period_id=period_id, target_month=None
            )

    return _run(run())


def test_toggle_off_custom_period_rejected_and_excluded(tmp_path):
    engine, factory = _world(tmp_path, toggle_a=False)
    try:
        periods = _periods(factory)
        custom = periods["Custom 21-30 Nov 2026"]
        with pytest.raises(UploadValidationError) as exc_info:
            _assert_importable_period(custom)
        assert "complete monthly boundaries" in str(exc_info.value.errors)
        items = _list_periods(factory)
        assert [item["label"] for item in items] == ["Full November 2026"]
        assert items[0]["month"] == "2026-11"
    finally:
        _run(engine.dispose())


def test_toggle_on_custom_period_accepted_and_listed(tmp_path):
    engine, factory = _world(tmp_path, toggle_a=True)
    try:
        periods = _periods(factory)
        custom = periods["Custom 21-30 Nov 2026"]
        assert _assert_importable_period(custom, allow_custom_period=True) is custom
        resolved = _resolve(factory, custom.id)
        assert resolved.id == custom.id
        items = _list_periods(factory)
        by_label = {item["label"]: item for item in items}
        assert by_label["Custom 21-30 Nov 2026"]["month"] == "2026-11"
        assert by_label["Full November 2026"]["month"] == "2026-11"
        assert "Spanning 21 Nov-10 Dec 2026" not in by_label
    finally:
        _run(engine.dispose())


def test_toggle_on_spanning_period_still_rejected(tmp_path):
    engine, factory = _world(tmp_path, toggle_a=True)
    try:
        periods = _periods(factory)
        spanning = periods["Spanning 21 Nov-10 Dec 2026"]
        with pytest.raises(UploadValidationError) as exc_info:
            _assert_importable_period(spanning, allow_custom_period=True)
        assert "single calendar month" in str(exc_info.value.errors)
        items = _list_periods(factory)
        assert all(
            item["label"] != "Spanning 21 Nov-10 Dec 2026" for item in items
        )
    finally:
        _run(engine.dispose())


def test_toggle_b_on_changes_nothing(tmp_path):
    engine, factory = _world(tmp_path, toggle_a=False, toggle_b=True)
    try:
        periods = _periods(factory)
        custom = periods["Custom 21-30 Nov 2026"]
        with pytest.raises(UploadValidationError):
            _assert_importable_period(custom)
        items = _list_periods(factory)
        assert [item["label"] for item in items] == ["Full November 2026"]
    finally:
        _run(engine.dispose())


def test_single_month_label():
    full = _custom_period(
        "Full", datetime(2026, 11, 1, tzinfo=YGN), datetime(2026, 12, 1, tzinfo=YGN)
    )
    assert _single_month_label(full) == "2026-11"
    custom_exclusive = _custom_period(
        "Custom",
        datetime(2026, 11, 21, tzinfo=YGN),
        datetime(2026, 12, 1, tzinfo=YGN),
    )
    assert _single_month_label(custom_exclusive) == "2026-11"
    custom_inclusive = _custom_period(
        "Custom",
        datetime(2026, 11, 21, 9, 0, tzinfo=YGN),
        datetime(2026, 11, 30, 14, 30, tzinfo=YGN),
    )
    assert _single_month_label(custom_inclusive) == "2026-11"
    spanning = _custom_period(
        "Spanning",
        datetime(2026, 11, 21, tzinfo=YGN),
        datetime(2026, 12, 10, 14, 30, tzinfo=YGN),
    )
    assert _single_month_label(spanning) is None
    empty = _custom_period(
        "Empty",
        datetime(2026, 11, 21, tzinfo=YGN),
        datetime(2026, 11, 21, tzinfo=YGN),
    )
    assert _single_month_label(empty) is None


# --- Part E: SA-only API enforcement (L13 follow-up, Cyber) ------------
# The SA-only UI is not enough: anyone holding system.settings.edit
# could flip the toggles by direct API call. The generic settings
# POST/PUT now require Super Admin for exactly these two keys; every
# other key is unchanged for the same user. The existing
# test_non_sa_flip_is_forbidden proves nothing about the SA check
# itself — its Admin has no permission at all, so enforce_permission
# 403s first. These tests give the non-SA user the permission, so
# only the SA gate can 403 them.


def _editor_user():
    """Non-SA user who HOLDS system.settings.edit (allow override)."""
    return SimpleNamespace(
        id=uuid4(),
        role=SimpleNamespace(name="Admin", permissions=[]),
        permission_overrides=[
            SimpleNamespace(
                permission=SimpleNamespace(code="system.settings.edit"),
                allowed=True,
                scope="ALL",
            )
        ],
    )


def _stored_setting(key, value):
    return SimpleNamespace(id=uuid4(), key=key, value=value)


@pytest.mark.asyncio
async def test_editor_cannot_create_either_kpi_toggle(monkeypatch):
    monkeypatch.setattr(system_router.repo, "get_setting_by_key", _none_setting)
    for key in (
        KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
        KPI_SYSTEM_ATTENDANCE_ENABLED_KEY,
    ):
        with pytest.raises(HTTPException) as exc_info:
            await create_new_setting(
                SystemSettingCreate(key=key, value={"enabled": True}),
                FakeAuditDB(),
                _editor_user(),
            )
        assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_editor_cannot_update_either_kpi_toggle(monkeypatch):
    async def find_setting(_db, key):
        return _stored_setting(key, {"enabled": False})

    monkeypatch.setattr(system_router.repo, "get_setting_by_key", find_setting)
    for key in (
        KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY,
        KPI_SYSTEM_ATTENDANCE_ENABLED_KEY,
    ):
        with pytest.raises(HTTPException) as exc_info:
            await update_existing_setting(
                key,
                SystemSettingUpdate(value={"enabled": True}),
                FakeAuditDB(),
                _editor_user(),
            )
        assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_sa_can_create_and_update_both_kpi_toggles(monkeypatch):
    async def find_setting(_db, _key):
        return None

    async def create_setting(_db, payload):
        return _stored_setting(payload.key, payload.value)

    async def update_setting(_db, setting, payload):
        return _stored_setting(setting.key, payload.value)

    monkeypatch.setattr(system_router.repo, "get_setting_by_key", find_setting)
    monkeypatch.setattr(system_router.repo, "create_setting", create_setting)
    created = await create_new_setting(
        SystemSettingCreate(
            key=KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY, value={"enabled": True}
        ),
        FakeAuditDB(),
        _sa_user(),
    )
    assert created.value == {"enabled": True}

    async def find_existing(_db, key):
        return _stored_setting(key, {"enabled": False})

    monkeypatch.setattr(system_router.repo, "get_setting_by_key", find_existing)
    monkeypatch.setattr(system_router.repo, "update_setting", update_setting)
    updated = await update_existing_setting(
        KPI_SYSTEM_ATTENDANCE_ENABLED_KEY,
        SystemSettingUpdate(value={"enabled": True}),
        FakeAuditDB(),
        _sa_user(),
    )
    assert updated.value == {"enabled": True}


@pytest.mark.asyncio
async def test_editor_other_settings_keys_unaffected(monkeypatch):
    """The SA gate is scoped to the two KPI keys only."""
    async def find_setting(_db, _key):
        return None

    async def create_setting(_db, payload):
        return _stored_setting(payload.key, payload.value)

    async def update_setting(_db, setting, payload):
        return _stored_setting(setting.key, payload.value)

    monkeypatch.setattr(system_router.repo, "get_setting_by_key", find_setting)
    monkeypatch.setattr(system_router.repo, "create_setting", create_setting)
    created = await create_new_setting(
        SystemSettingCreate(key="maintenance_mode", value={}),
        FakeAuditDB(),
        _editor_user(),
    )
    assert created.key == "maintenance_mode"

    async def find_existing(_db, key):
        return _stored_setting(key, {})

    monkeypatch.setattr(system_router.repo, "get_setting_by_key", find_existing)
    monkeypatch.setattr(system_router.repo, "update_setting", update_setting)
    updated = await update_existing_setting(
        "maintenance_mode",
        SystemSettingUpdate(value={"enabled": True}),
        FakeAuditDB(),
        _editor_user(),
    )
    assert updated.value == {"enabled": True}


@pytest.mark.asyncio
async def test_editor_uppercase_kpi_key_still_forbidden(monkeypatch):
    """The gate lowercases the key — casing must not bypass it."""
    monkeypatch.setattr(system_router.repo, "get_setting_by_key", _none_setting)
    with pytest.raises(HTTPException) as exc_info:
        await create_new_setting(
            SystemSettingCreate(
                key=KPI_ALLOW_CUSTOM_PERIOD_UPLOAD_KEY.upper(),
                value={"enabled": True},
            ),
            FakeAuditDB(),
            _editor_user(),
        )
    assert exc_info.value.status_code == 403


async def _none_setting(_db, _key):
    return None
