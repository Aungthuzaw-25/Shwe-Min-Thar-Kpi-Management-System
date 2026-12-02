"""Super Admin TOTP (Google Authenticator) MFA + peer-confirmed recovery.

Pure TOTP (RFC 6238) with the standard library only — no new
dependency. A TOTP secret is generated at SA first login, shown as
a QR code by the frontend (the backend returns the otpauth URL +
manual key; it never renders images), and confirmed by the first
verified code. Afterwards every password login for that SA also
needs the current 6-digit code, and a TOTP code alone re-enters a
logged-out or password-locked SA (audit + rate limit, never a
silent bypass).

Secrets are stored ENCRYPTED (Fernet, key from the
``TOTP_ENCRYPTION_KEY`` server env var). If the key is missing or
bad, MFA endpoints fail CLOSED (503) — they never skip MFA.
Phone loss is handled only by another SA: a RESET request that a
peer must confirm. An SA may also ask a peer to confirm turning
their own MFA off (DISABLE request), or another SA may turn an
SA's MFA off directly as an audited action. Printed backup codes
and email OTP do not exist in this flow — email is notices only.

Optional MFA for Admin/HR (2026-11-06): the SAME machinery (same
key, same verification, same 5-wrong -> 1-hour freeze, same
tables) serves Admin and HR users who OPT IN via
``/api/v1/auth/user-mfa/*``. It is never mandatory and never forced
at login unless the user enrolled. Their recovery is the same
peer-SA reset (an SA approves, never self-approved) — the SA-only
gates stay SA-only: only SAs approve, only SAs list requests, and
the SA recovery endpoints refuse non-SA callers.
"""

import base64
import hashlib
import hmac
import logging
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.background_jobs.notification_jobs import send_email_notification
from app.core.config import settings
from app.database.bootstrap import SUPER_ADMIN_ROLE_NAMES
from app.models.audit_log import AuditLog
from app.modules.auth.models import (
    AuthSession,
    SAMfaRequest,
    SATotpAttempt,
    SATotpSecret,
    SATotpUsedStep,
)
from app.modules.users.models import Role, User

logger = logging.getLogger(__name__)

TOTP_DIGITS = 6
TOTP_PERIOD_SECONDS = 30
TOTP_WINDOW_STEPS = 1  # accept previous / current / next step
MAX_TOTP_WRONG = 5
TOTP_FREEZE_MINUTES = 60
TOTP_ISSUER = "Shwe Min Thar KPI"


class MFAConfigError(Exception):
    """TOTP encryption is not configured or the key is unusable."""


def utcnow() -> datetime:
    # Naive UTC, matching every other timestamp in this codebase
    # (PG/SQLite DateTime columns store naive UTC here).
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# TOTP cryptography (stdlib only)
# ---------------------------------------------------------------------------


def _fernet_keys() -> list[tuple[str, Fernet]]:
    """Configured keys in try order: current, then previous (if set).

    Key rotation (2026-11-06) is a two-env-var transition, no table:
    while rotating, TOTP_ENCRYPTION_KEY_PREVIOUS holds the old key so
    secrets encrypted under it still decrypt; new secrets always use
    the current key, and every successful login re-encrypts a
    previous-key secret under the current key (see
    reencrypt_if_previous_key). A configured-but-invalid key fails
    closed — a typo'd rotation key must never silently disable
    decryption under that key.
    """
    keys: list[tuple[str, Fernet]] = []
    current = (getattr(settings, "TOTP_ENCRYPTION_KEY", None) or "").strip()
    if not current:
        raise MFAConfigError(
            "TOTP_ENCRYPTION_KEY is not set — MFA cannot be set up or verified."
        )
    try:
        keys.append(("current", Fernet(current)))
    except Exception as exc:  # malformed key value
        raise MFAConfigError("TOTP_ENCRYPTION_KEY is not a valid Fernet key.") from exc
    previous = (getattr(settings, "TOTP_ENCRYPTION_KEY_PREVIOUS", None) or "").strip()
    if previous:
        try:
            keys.append(("previous", Fernet(previous)))
        except Exception as exc:
            raise MFAConfigError(
                "TOTP_ENCRYPTION_KEY_PREVIOUS is not a valid Fernet key."
            ) from exc
    return keys


def _fernet() -> Fernet:
    return _fernet_keys()[0][1]


def encrypt_secret(secret: str) -> str:
    """Encrypt under the CURRENT key only — never the previous one."""
    return _fernet().encrypt(secret.encode()).decode()


def decrypt_secret(secret_encrypted: str) -> str:
    plaintext, _label = decrypt_secret_with_key(secret_encrypted)
    return plaintext


def decrypt_secret_with_key(secret_encrypted: str) -> tuple[str, str]:
    """Decrypt with the current key, then the previous one.

    Returns (plaintext, key label "current" | "previous"). Callers
    use the label for lazy re-encryption after a successful verify
    and for the rotation status counts.
    """
    last_error: Exception | None = None
    for label, cipher in _fernet_keys():
        try:
            return cipher.decrypt(secret_encrypted.encode()).decode(), label
        except (InvalidToken, ValueError) as exc:
            last_error = exc
    raise MFAConfigError("Stored TOTP secret cannot be decrypted.") from last_error


def reencrypt_if_previous_key(row: SATotpSecret, secret: str, key_label: str) -> None:
    """After a successful verify, move a previous-key secret to the
    current key (lazy rotation migration). Only mutates the row — the
    caller commits. Called only after the presented code was fully
    accepted (step consumed), never on a failed or replayed code."""
    if key_label == "previous":
        row.secret_encrypted = encrypt_secret(secret)


def key_fingerprint(key: str | None) -> str | None:
    """First 12 hex chars of SHA-256 — identifies a key in the status
    endpoint without revealing any of it."""
    if not key:
        return None
    return hashlib.sha256(key.strip().encode()).hexdigest()[:12]


async def key_rotation_status(db: AsyncSession) -> dict:
    """Counts of SA TOTP secrets per decryption key (SA-only read).

    Raises MFAConfigError when no usable current key is configured
    (the endpoint then answers 503, like every MFA endpoint). A
    secret that decrypts under neither key is "undecryptable" — that
    is what happens when a key was changed WITHOUT setting the
    previous key, and those SAs need break-glass to re-enroll.
    """
    _fernet_keys()  # fail closed here when the current key is unusable
    rows = (await db.execute(select(SATotpSecret))).scalars().all()
    counts = {"total": len(rows), "current": 0, "previous": 0, "undecryptable": 0}
    for row in rows:
        try:
            _, label = decrypt_secret_with_key(row.secret_encrypted)
            counts[label] += 1
        except MFAConfigError:
            counts["undecryptable"] += 1
    previous_configured = bool(
        (getattr(settings, "TOTP_ENCRYPTION_KEY_PREVIOUS", None) or "").strip()
    )
    return {
        "current_key_fingerprint": key_fingerprint(
            getattr(settings, "TOTP_ENCRYPTION_KEY", None)
        ),
        "previous_key_configured": previous_configured,
        "break_glass_configured": bool(
            (getattr(settings, "SA_MFA_BREAK_GLASS_TOKEN", None) or "").strip()
        ),
        "secrets_total": counts["total"],
        "secrets_on_current_key": counts["current"],
        "secrets_on_previous_key": counts["previous"],
        "secrets_undecryptable": counts["undecryptable"],
        "rotation_complete": (
            counts["previous"] == 0 and counts["undecryptable"] == 0
        ),
    }


def break_glass_configured() -> bool:
    return bool(
        (getattr(settings, "SA_MFA_BREAK_GLASS_TOKEN", None) or "").strip()
    )


def verify_break_glass_token(provided: str | None) -> bool:
    """Constant-time check against the server env value. False when
    unconfigured or when the value does not match — no oracle."""
    expected = (getattr(settings, "SA_MFA_BREAK_GLASS_TOKEN", None) or "").strip()
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected, provided.strip())


def generate_secret() -> str:
    """A fresh 160-bit secret, base32 — what Authenticator scans."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def otpauth_url(secret: str, account_email: str) -> str:
    label = f"{quote(TOTP_ISSUER)}:{quote(account_email)}"
    return (
        f"otpauth://totp/{label}"
        f"?secret={secret}&issuer={quote(TOTP_ISSUER)}"
        f"&digits={TOTP_DIGITS}&period={TOTP_PERIOD_SECONDS}"
    )


def _totp_at(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    msg = struct.pack(">Q", step)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (
        (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF)
        % (10 ** TOTP_DIGITS)
    )
    return str(code).zfill(TOTP_DIGITS)


def normalize_code(raw: str | None) -> str:
    if not raw:
        return ""
    return raw.strip().replace(" ", "").replace("-", "")


def matching_step(secret: str, raw_code: str, now: float | None = None) -> int | None:
    """The 30-second step a 6-digit code matches, or None.

    Accepts previous/current/next step (clock drift tolerance).
    """
    code = normalize_code(raw_code)
    if len(code) != TOTP_DIGITS or not code.isdigit():
        return None
    current = int((now if now is not None else time.time()) // TOTP_PERIOD_SECONDS)
    for step in range(current - TOTP_WINDOW_STEPS, current + TOTP_WINDOW_STEPS + 1):
        if hmac.compare_digest(_totp_at(secret, step), code):
            return step
    return None


def verify_code(secret: str, raw_code: str, now: float | None = None) -> bool:
    """Verify-only check (setup confirm, recovery): does the code
    match, with no tracking. Only the password-login path consumes
    steps (see consume_totp_step) — that is what keeps enroll ->
    immediate-login working: confirm verifies code X without
    consuming its step, so the first login with code X still passes.
    """
    return matching_step(secret, raw_code, now=now) is not None


async def consume_totp_step(db: AsyncSession, user_id: UUID, step: int) -> bool:
    """Consume a step for a login or recovery use (strict no-reuse).

    Returns False when the step was already consumed by an earlier
    login or recovery — the presented code is then rejected even
    inside its window. Steps older than the accepted window are
    pruned first, so the table stays tiny. The (user_id, step)
    unique pair fails a concurrent double-use closed: the losing
    insert hits the constraint inside a savepoint, leaving the
    outer transaction untouched. Setup confirm never consumes.
    """
    current = int(time.time() // TOTP_PERIOD_SECONDS)
    await db.execute(
        delete(SATotpUsedStep).where(
            SATotpUsedStep.user_id == user_id,
            SATotpUsedStep.step < current - TOTP_WINDOW_STEPS,
        )
    )
    try:
        async with db.begin_nested():
            db.add(SATotpUsedStep(user_id=user_id, step=step))
    except IntegrityError:
        return False
    return True


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def is_super_admin(user: User) -> bool:
    return getattr(user.role, "name", None) in SUPER_ADMIN_ROLE_NAMES


# Roles that may OPT IN to TOTP MFA (2026-11-06). Super Admins are
# covered by is_super_admin above; Department Users may not enroll.
OPTIONAL_MFA_ROLE_NAMES = ("Admin", "HR")


def is_admin_or_hr(user: User) -> bool:
    return getattr(user.role, "name", None) in OPTIONAL_MFA_ROLE_NAMES


def is_mfa_enrollable(user: User) -> bool:
    """Any role that may hold a confirmed TOTP enrollment."""
    return is_super_admin(user) or is_admin_or_hr(user)


async def count_active_super_admins(db: AsyncSession, exclude_user_id: UUID | None = None) -> int:
    stmt = (
        select(func.count(User.id))
        .select_from(User)
        .join(Role, User.role_id == Role.id)
        .where(
            User.is_deleted == False,  # noqa: E712
            User.is_active == True,  # noqa: E712
            Role.name.in_(list(SUPER_ADMIN_ROLE_NAMES)),
        )
    )
    if exclude_user_id is not None:
        stmt = stmt.where(User.id != exclude_user_id)
    result = await db.execute(stmt)
    return int(result.scalar_one() or 0)


async def get_secret_row(db: AsyncSession, user_id: UUID) -> SATotpSecret | None:
    result = await db.execute(select(SATotpSecret).where(SATotpSecret.user_id == user_id))
    return result.scalars().first()


async def confirmed_secret(db: AsyncSession, user_id: UUID) -> SATotpSecret | None:
    row = await get_secret_row(db, user_id)
    return row if row and row.is_confirmed else None


async def has_confirmed_totp(db: AsyncSession, user_id: UUID) -> bool:
    return await confirmed_secret(db, user_id) is not None


async def mfa_setup_required(db: AsyncSession, user: User) -> bool:
    """True for a Super Admin whose TOTP is not enrolled yet."""
    if not is_super_admin(user):
        return False
    return not await has_confirmed_totp(db, user.id)


async def single_sa_warning(db: AsyncSession, user: User) -> bool:
    """True when the caller is an SA and only one active SA exists."""
    if not is_super_admin(user):
        return False
    return await count_active_super_admins(db) == 1


async def sa_flags(db: AsyncSession, user: User) -> tuple[bool, bool]:
    """(mfa_setup_required, single_sa_warning) in ONE round trip.

    /auth/me used to await mfa_setup_required + single_sa_warning
    sequentially (two DB trips, two waves). Both answers come from
    small aggregates, so one SELECT with two scalar subqueries
    returns both — same values as the two separate functions, which
    stay untouched for their other callers. Non-SA callers still
    short-circuit with zero trips.
    """
    if not is_super_admin(user):
        return False, False
    stmt = select(
        select(func.count(SATotpSecret.id))
        .where(
            SATotpSecret.user_id == user.id,
            SATotpSecret.is_confirmed == True,  # noqa: E712
        )
        .scalar_subquery(),
        select(func.count(User.id))
        .select_from(User)
        .join(Role, User.role_id == Role.id)
        .where(
            User.is_deleted == False,  # noqa: E712
            User.is_active == True,  # noqa: E712
            Role.name.in_(list(SUPER_ADMIN_ROLE_NAMES)),
        )
        .scalar_subquery(),
    )
    confirmed_count, sa_count = (await db.execute(stmt)).one()
    return confirmed_count == 0, sa_count == 1


async def other_active_sa_emails(db: AsyncSession, exclude_user_id: UUID) -> list[str]:
    stmt = (
        select(User.email)
        .join(Role, User.role_id == Role.id)
        .where(
            User.is_deleted == False,  # noqa: E712
            User.is_active == True,  # noqa: E712
            Role.name.in_(list(SUPER_ADMIN_ROLE_NAMES)),
            User.id != exclude_user_id,
        )
    )
    result = await db.execute(stmt)
    return [row for row in result.scalars().all() if row]


async def audit_mfa(
    db: AsyncSession,
    *,
    actor_id: UUID | None,
    action: str,
    target_user_id: UUID,
    details: dict | None = None,
) -> None:
    db.add(
        AuditLog(
            user_id=actor_id,
            action=action,
            table_name="users",
            record_id=str(target_user_id),
            old_value={},
            new_value=details or {},
        )
    )


async def revoke_all_sessions(db: AsyncSession, user_id: UUID) -> int:
    """Revoke every session of an account (peer reset / disable)."""
    result = await db.execute(
        select(AuthSession).where(
            AuthSession.user_id == user_id,
            AuthSession.revoked_at.is_(None),
        )
    )
    count = 0
    for session in result.scalars().all():
        session.revoked_at = utcnow()
        count += 1
    return count


async def revoke_other_sessions(db: AsyncSession, user_id: UUID, keep_session_id: UUID | None = None) -> int:
    result = await db.execute(
        select(AuthSession).where(
            AuthSession.user_id == user_id,
            AuthSession.revoked_at.is_(None),
        )
    )
    count = 0
    for session in result.scalars().all():
        if keep_session_id is not None and session.id == keep_session_id:
            continue
        session.revoked_at = utcnow()
        count += 1
    return count


async def clear_totp_for_user(db: AsyncSession, user_id: UUID) -> None:
    """Remove an SA's TOTP secret + attempt row (reset / disable)."""
    await db.execute(delete(SATotpSecret).where(SATotpSecret.user_id == user_id))
    await db.execute(delete(SATotpAttempt).where(SATotpAttempt.user_id == user_id))


async def send_notice_best_effort(email: str, title: str, message: str) -> None:
    try:
        await send_email_notification(email, title, message)
    except Exception as exc:  # notices must never break the flow
        logger.warning("MFA notice email failed for %s: %s", email, exc)


# ---------------------------------------------------------------------------
# Freeze (5 wrong codes -> 1 hour, per account, TOTP entry only)
# ---------------------------------------------------------------------------


async def get_attempt_row(db: AsyncSession, user_id: UUID) -> SATotpAttempt | None:
    result = await db.execute(select(SATotpAttempt).where(SATotpAttempt.user_id == user_id))
    return result.scalars().first()


async def is_totp_frozen(db: AsyncSession, user_id: UUID) -> datetime | None:
    row = await get_attempt_row(db, user_id)
    if not row or not row.frozen_until:
        return None
    now = utcnow()
    frozen = row.frozen_until
    if frozen.tzinfo is not None:
        frozen = frozen.replace(tzinfo=None)
    if frozen > now:
        return frozen
    # Expired freeze: a fresh start, not a permanent lock.
    row.failed_attempts = 0
    row.frozen_until = None
    return None


async def record_wrong_totp(db: AsyncSession, user_id: UUID, *, source: str) -> None:
    """Count a wrong TOTP code; on the 5th, freeze the account for
    1 hour and stage one in-app notice for the Super Admins.

    ``source`` is a short human label for where the code came from
    ("login", "MFA confirm", "MFA disable", "OAuth login",
    "authenticator recovery") — the helper cannot know the endpoint,
    so every caller must name itself.

    Only a FRESH freeze notifies: if the account is already frozen
    this call changes nothing — no extension, no second notice. (A
    frozen retry never reaches here anyway, because every caller
    checks is_totp_frozen first.) An expired freeze counts from zero
    again, so a second freeze later is a new trigger and notifies
    again.
    """
    row = await get_attempt_row(db, user_id)
    if row is None:
        row = SATotpAttempt(user_id=user_id, failed_attempts=0)
        db.add(row)
    frozen = row.frozen_until
    if frozen is not None and frozen.tzinfo is not None:
        frozen = frozen.replace(tzinfo=None)
    if frozen is not None and frozen > utcnow():
        return  # already frozen — no extension, no second notice
    row.failed_attempts = (row.failed_attempts or 0) + 1
    if row.failed_attempts >= MAX_TOTP_WRONG:
        row.frozen_until = utcnow() + timedelta(minutes=TOTP_FREEZE_MINUTES)
        await _notify_super_admins_of_freeze(db, user_id, source, row.frozen_until)


async def _notify_super_admins_of_freeze(
    db: AsyncSession, user_id: UUID, source: str, frozen_until: datetime
) -> None:
    """Stage one dashboard notice for every other active SA.

    Names the frozen account (email + role), the endpoint the codes
    came from, and when the freeze ends, and points at the peer-SA
    authenticator reset as the way back for a real user locked out.
    In-app (DASHBOARD channel) only — no email — same family as the
    other SA admin notices. The caller commits, so this only stages.
    A missing user row notifies nobody (fail silent, never break the
    freeze itself).
    """
    from app.services.authority_notice import stage_super_admin_notice

    found = (
        await db.execute(
            select(User.email, Role.name)
            .join(Role, User.role_id == Role.id)
            .where(User.id == user_id)
        )
    ).first()
    if found is None:
        return
    email, role_name = found
    until = frozen_until
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    await stage_super_admin_notice(
        db,
        actor_id=user_id,
        title=f"Authenticator frozen: {email}",
        message=(
            f"{email} ({role_name or 'Unknown role'}) entered 5 wrong "
            f"authenticator codes on {source} and is frozen for 1 hour, "
            f"until {until.isoformat()}. If this is a real user locked "
            "out, use the peer-SA authenticator reset to restore their "
            "access."
        ),
    )


def frozen_error(frozen_until: datetime) -> HTTPException:
    """Distinct frozen error (2026-11-13): the Frontend shows
    '1 hour, try again' instead of the generic invalid-code error.

    429 + code MFA_FROZEN + frozen_until (UTC ISO) — the Frontend
    matches on the code, not the bare status (the login rate limiter
    also answers 429). Wrong codes keep the generic error; only a
    frozen account gets this shape. Zenn decided the UX wins over
    the frozen-vs-wrong oracle.
    """
    until = frozen_until
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    return HTTPException(
        status_code=429,
        detail={
            "code": "MFA_FROZEN",
            "message": "Too many wrong authenticator codes. Try again after the freeze ends.",
            "frozen_until": until.isoformat(),
        },
    )


async def clear_totp_attempts(db: AsyncSession, user_id: UUID) -> None:
    row = await get_attempt_row(db, user_id)
    if row is not None:
        row.failed_attempts = 0
        row.frozen_until = None


async def pending_request(db: AsyncSession, user_id: UUID) -> SAMfaRequest | None:
    result = await db.execute(
        select(SAMfaRequest).where(
            SAMfaRequest.user_id == user_id,
            SAMfaRequest.status == "PENDING",
        )
    )
    return result.scalars().first()
