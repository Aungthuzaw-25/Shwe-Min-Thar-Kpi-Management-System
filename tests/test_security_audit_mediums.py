"""Cyber re-audit (2026-12-02, main 3e2814f) — the 4 security MEDIUMs.

M1: SA recovery cookies must carry Secure on HTTPS (same helper as
    login/OAuth/refresh).
M2: entrypoint.sh must not trust X-Forwarded-For from "*" (rate limits
    + audit IPs read the client IP from XFF).
M3: user-controlled names must not become formulas in the .xlsx
    template export or the retention CSV download.
M4(1): every formula transition must write an audit row (part 2 — the
    self-approval ban — is NOT built here; it needs Zenn's call).
"""

import asyncio
import base64
import csv
import hashlib
import hmac
import io
import struct
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core import cache as cache_module
from app.core.config import settings
from app.core.security import get_password_hash
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.modules.auth import router as auth_router
from app.modules.departments.models import Department, UserDepartment
from app.modules.kpi.models import (
    FormulaScope,
    FormulaStatus,
    KPIPeriod,
    KPIPeriodStatus,
    KPIFormula,
    KPIRecord,
    KPIScoringRuleItem,
    KPIStatus,
    PeriodType,
)
from app.modules.users.models import Position, Role, User
from app.utils.spreadsheet_safety import safe_spreadsheet_value

PASSWORD = "StrongPass!123"
REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# M3 unit: the shared sanitiser
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("leader", ["=", "+", "-", "@", "|", "%"])
def test_safe_spreadsheet_value_prefixes_formula_leaders(leader):
    assert safe_spreadsheet_value(f"{leader}2+2") == f"'{leader}2+2"


@pytest.mark.parametrize("leader", ["=", "+", "-", "@", "|", "%"])
def test_safe_spreadsheet_value_prefixes_after_leading_whitespace(leader):
    assert safe_spreadsheet_value(f"  {leader}2+2") == f"'  {leader}2+2"


def test_safe_spreadsheet_value_leaves_normal_values_alone():
    assert safe_spreadsheet_value("Ko Aung") == "Ko Aung"
    assert safe_spreadsheet_value("aung@example.com") == "aung@example.com"
    assert safe_spreadsheet_value("") == ""
    assert safe_spreadsheet_value("   ") == "   "
    assert safe_spreadsheet_value("Price - 50% off") == "Price - 50% off"


def test_safe_spreadsheet_value_passes_non_strings_through():
    assert safe_spreadsheet_value(None) is None
    assert safe_spreadsheet_value(42) == 42
    assert safe_spreadsheet_value(4.5) == 4.5


# ---------------------------------------------------------------------------
# M2: entrypoint.sh proxy trust
# ---------------------------------------------------------------------------


def test_entrypoint_restricts_forwarded_allow_ips():
    script = (REPO_ROOT / "entrypoint.sh").read_text()
    assert 'FORWARDED_ALLOW_IPS="${FORWARDED_ALLOW_IPS:-127.0.0.1}"' in script
    assert '--forwarded-allow-ips "$FORWARDED_ALLOW_IPS"' in script
    assert '--proxy-allow-from "$FORWARDED_ALLOW_IPS"' in script
    for line in script.splitlines():
        if "forwarded-allow-ips" in line or "proxy-allow-from" in line:
            assert '"*"' not in line, line


def test_env_example_documents_forwarded_allow_ips():
    example = (REPO_ROOT / ".env.example").read_text()
    assert "FORWARDED_ALLOW_IPS" in example
    assert "127.0.0.1" in example


# ---------------------------------------------------------------------------
# Shared world: M3 template + M3 CSV + M4
# ---------------------------------------------------------------------------


class FakeRedis:
    def __init__(self):
        self.store = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None):
        self.store[key] = value

    async def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)


def _categories():
    return [
        {
            "name": "Attendance",
            "weight": 1.0,
            "max_score": 5.0,
            "evaluation_type": "DEDUCTION",
            "deductions": [
                {
                    "name": "Late Arrival",
                    "measure_type": "count",
                    "rules": [{"operator": ">=", "value": 2, "deduct_score": 2}],
                }
            ],
        }
    ]


def _scoring_rules():
    return [
        KPIScoringRuleItem(
            category_name="attendance",
            rule_name="late arrival",
            measure_type="count",
            operator=">=",
            target_value=2,
            deduct_score=2,
        )
    ]


@pytest.fixture()
def world(tmp_path, monkeypatch):
    db_file = tmp_path / "audit-mediums.db"
    sync_engine = create_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(sync_engine)
    session = sessionmaker(sync_engine)()
    async_engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    factory = async_sessionmaker(async_engine, expire_on_commit=False)

    sa_role = Role(id=uuid4(), name="Super Admin")
    du_role = Role(id=uuid4(), name="Department User")
    dept = Department(id=uuid4(), name="Alpha")
    position = Position(id=uuid4(), name="Sales Executive", department_id=dept.id)
    session.add_all([sa_role, du_role, dept, position])
    session.flush()
    sa = User(
        id=uuid4(), email="sa@example.com", first_name="Super", last_name="Admin",
        hashed_password=get_password_hash(PASSWORD),
        local_password_enabled=True, must_change_password=False,
        is_active=True, role_id=sa_role.id, position_id=position.id,
        user_departments=[UserDepartment(department_id=dept.id, user_level="L0", is_deleted=False)],
    )
    evil = User(
        id=uuid4(), email="evil@example.com", first_name="=2+2", last_name="Evil",
        hashed_password=get_password_hash(PASSWORD),
        local_password_enabled=True, must_change_password=False,
        is_active=True, role_id=du_role.id, position_id=position.id,
        user_departments=[UserDepartment(department_id=dept.id, user_level="L2", is_deleted=False)],
    )
    session.add_all([sa, evil])
    session.flush()
    period = KPIPeriod(
        label="Dec 2026",
        # Naive datetimes are read as UTC and shown in Yangon (+6:30):
        # Dec 1 00:00 Yangon == Nov 30 17:30 UTC, Jan 1 00:00 == Dec 31 17:30.
        start_date=datetime(2026, 11, 30, 17, 30),
        end_date=datetime(2026, 12, 31, 17, 30),
        status=KPIPeriodStatus.OPEN,
        is_deleted=False,
    )
    active_formula = KPIFormula(
        name="Sales 2026", department_id=dept.id, position_name=position.name,
        position_id=position.id, user_level="L2", categories=_categories(),
        scope=FormulaScope.DEPARTMENT, is_active=True,
        status=FormulaStatus.ACTIVE, effective_month="2026-12",
        version=1, is_deleted=False, scoring_rules=_scoring_rules(),
    )
    draft_formula = KPIFormula(
        name="Sales 2027 draft", department_id=dept.id, position_name=position.name,
        position_id=position.id, user_level="L2", categories=_categories(),
        scope=FormulaScope.DEPARTMENT, is_active=True,
        status=FormulaStatus.DRAFT, effective_month="2027-01",
        version=1, is_deleted=False, scoring_rules=_scoring_rules(),
    )
    record = KPIRecord(
        user_id=evil.id, department_id=dept.id,
        period_type=PeriodType.MONTHLY,
        period_start=datetime(2025, 3, 1, tzinfo=timezone.utc),
        period_end=datetime(2025, 3, 28, tzinfo=timezone.utc),
        weighted_score=4.0, raw_score=4.0, percentage=80.0,
        status_bucket=KPIStatus.GOOD,
        employee_name="=2+2 Evil", department_name="Alpha",
    )
    session.add_all([period, active_formula, draft_formula, record])
    session.commit()

    monkeypatch.setattr(cache_module, "_client", FakeRedis())
    monkeypatch.setattr(cache_module, "_client_unavailable", False)
    auth_router.limiter.enabled = False
    if hasattr(app.state, "limiter"):
        app.state.limiter.enabled = False

    async def override_get_db():
        async with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app, raise_server_exceptions=False) as client:
        client.factory = factory
        client.sa_id = sa.id
        client.evil_id = evil.id
        client.period_id = period.id
        client.draft_formula_id = draft_formula.id
        yield client
    app.dependency_overrides.pop(get_db, None)
    auth_router.limiter.enabled = True
    if hasattr(app.state, "limiter"):
        app.state.limiter.enabled = True
    session.close()


def _sa_headers(world):
    resp = world.post(
        "/api/v1/auth/login",
        json={"email": "sa@example.com", "password": PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


# --- M3: template export ---------------------------------------------------


def test_template_export_neutralises_formula_name(world):
    headers = _sa_headers(world)
    resp = world.get(
        "/api/v1/kpi-uploads/export-template",
        params={"period_id": str(world.period_id)},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    workbook = load_workbook(io.BytesIO(resp.content))
    sheet = workbook["KPI_Data"]
    headers_row = [cell.value for cell in next(sheet.iter_rows(min_row=1, max_row=1))]
    name_col = headers_row.index("Employee Name")
    names = [
        row[name_col].value
        for row in sheet.iter_rows(min_row=2)
        if row[name_col].value is not None
    ]
    # openpyxl reads the stored value back; the evil name must carry
    # the text-marker quote, never arrive as a formula.
    assert "'=2+2 Evil" in names, names
    assert not any(
        isinstance(value, str) and value.startswith("=")
        for value in names
    )


# --- M3: retention CSV -----------------------------------------------------


def test_retention_csv_neutralises_formula_name(world):
    headers = _sa_headers(world)
    resp = world.get(
        "/api/v1/system/report-download",
        params={"report_type": "MONTHLY", "year": 2025, "month": 3, "scope": "company"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    rows = list(csv.reader(io.StringIO(resp.text)))
    data = [row for row in rows[1:] if row and not row[0].startswith(("Department average", "Company average"))]
    assert len(data) == 1, rows
    assert data[0][0] == "'=2+2 Evil", data
    assert data[0][1] == "evil@example.com"


# --- M4(1): transition audit row -------------------------------------------


def test_formula_transitions_write_audit_rows(world):
    headers = _sa_headers(world)
    formula_id = str(world.draft_formula_id)

    submit = world.post(f"/api/v1/kpi/formulas/{formula_id}/submit", headers=headers)
    assert submit.status_code == 200, submit.text
    assert submit.json()["status"] == "REVIEW"

    approve = world.post(f"/api/v1/kpi/formulas/{formula_id}/approve", headers=headers)
    assert approve.status_code == 200, approve.text
    assert approve.json()["status"] == "APPROVED"

    async def _audit():
        async with world.factory() as db:
            return (await db.execute(
                select(AuditLog).where(
                    AuditLog.action == "FORMULA_STATUS_CHANGED",
                    AuditLog.record_id == formula_id,
                ).order_by(AuditLog.created_at)
            )).scalars().all()

    rows = asyncio.run(_audit())
    assert len(rows) == 2, [(r.old_value, r.new_value) for r in rows]
    assert rows[0].old_value == {"status": "DRAFT"}
    assert rows[0].new_value == {"status": "REVIEW"}
    assert rows[1].old_value == {"status": "REVIEW"}
    assert rows[1].new_value == {"status": "APPROVED"}
    assert all(r.user_id == world.sa_id for r in rows)
    assert all(r.table_name == "kpi_formulas" for r in rows)


# ---------------------------------------------------------------------------
# M1: recovery cookies — own HTTPS world (TOTP enrolment)
# ---------------------------------------------------------------------------


def _totp_code(secret: str, at: float | None = None) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    step = int((at if at is not None else time.time()) // 30)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF) % 1000000
    return str(code).zfill(6)


@pytest.fixture()
def https_world(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "TOTP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(cache_module, "_client", FakeRedis())
    monkeypatch.setattr(cache_module, "_client_unavailable", False)
    auth_router.limiter.enabled = False
    if hasattr(app.state, "limiter"):
        app.state.limiter.enabled = False

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm1.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _init():
        async with engine.begin() as conn:
            await conn.run_sync(lambda c: Base.metadata.create_all(c))
        async with factory() as db:
            sa_role = Role(id=uuid4(), name="Super Admin")
            db.add(sa_role)
            await db.flush()
            db.add(User(
                id=uuid4(), email="sa1@example.com", first_name="sa1",
                last_name="Test", hashed_password=get_password_hash(PASSWORD),
                local_password_enabled=True, must_change_password=False,
                is_active=True, role_id=sa_role.id,
            ))
            await db.commit()

    asyncio.run(_init())

    async def override_get_db():
        async with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    yield factory
    app.dependency_overrides.pop(get_db, None)
    auth_router.limiter.enabled = True
    if hasattr(app.state, "limiter"):
        app.state.limiter.enabled = True


def _enroll(client, email):
    login = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    setup = client.post("/api/v1/auth/sa-mfa/setup", headers=headers)
    assert setup.status_code == 200, setup.text
    key = setup.json()["manual_key"]
    confirm = client.post(
        "/api/v1/auth/sa-mfa/confirm",
        json={"code": _totp_code(key)}, headers=headers,
    )
    assert confirm.status_code == 200, confirm.text
    return key


def _recover(client, email, key):
    return client.post(
        "/api/v1/auth/sa-mfa/recover",
        json={"email": email, "code": _totp_code(key)},
    )


def _cookie_secure_flags(response):
    """Map cookie name -> whether its Set-Cookie carries Secure."""
    flags = {}
    for header in response.headers.get_list("set-cookie"):
        name = header.split("=", 1)[0].strip()
        flags[name] = "secure" in header.lower()
    return flags


def test_recovery_cookies_carry_secure_on_https(https_world):
    with TestClient(app, base_url="https://kpi.example.com", raise_server_exceptions=False) as client:
        key = _enroll(client, "sa1@example.com")
        recovered = _recover(client, "sa1@example.com", key)
        assert recovered.status_code == 200, recovered.text
        flags = _cookie_secure_flags(recovered)
        assert flags.get("access_token") is True, recovered.headers.get_list("set-cookie")
        assert flags.get("refresh_token") is True, recovered.headers.get_list("set-cookie")


def test_recovery_cookies_no_secure_on_plain_http(https_world):
    # The flag is conditional by design: plain local HTTP keeps
    # working without Secure (same helper login uses).
    with TestClient(app, raise_server_exceptions=False) as client:
        key = _enroll(client, "sa1@example.com")
        recovered = _recover(client, "sa1@example.com", key)
        assert recovered.status_code == 200, recovered.text
        flags = _cookie_secure_flags(recovered)
        assert flags.get("access_token") is False, recovered.headers.get_list("set-cookie")
        assert flags.get("refresh_token") is False, recovered.headers.get_list("set-cookie")
