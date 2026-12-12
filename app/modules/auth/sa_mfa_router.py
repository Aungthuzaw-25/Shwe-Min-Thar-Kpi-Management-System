"""Super Admin TOTP (Google Authenticator) MFA endpoints.

Mounted under ``/api/v1/auth`` as ``/sa-mfa/*``:

- ``POST /sa-mfa/setup`` (authed SA): start enrollment — returns
  the otpauth URL (the frontend renders the QR) + manual key.
- ``POST /sa-mfa/confirm`` (authed SA): prove the first code.
- ``GET /sa-mfa/status`` (authed SA): enrolled / setup required.
- ``POST /sa-mfa/recover`` (public): TOTP re-entry for a logged-out
  or password-locked SA — one generic failure message for every
  failure, so nothing about the account leaks.
- ``POST /sa-mfa/recover-available`` (public): does the entered
  email belong to an enrolled SA, i.e. should the login page even
  offer "Recover with Authenticator"? True only for an enrolled
  SA; nonexistent / non-SA / unenrolled all answer False alike.
- ``POST /sa-mfa/break-glass-reset-password`` (public): owner-token
  password reset for an UNENROLLED SA who forgot the password —
  email + break-glass token + new password, no current password,
  no TOTP. Enrolled SAs are refused (they use recover instead).
  One generic failure for every bad input, audited, other SAs
  notified, token rotation reminded after use.
- ``POST /sa-mfa/reset-password`` (via_recovery session only):
  set a new password once, without the old password.
- ``POST /sa-mfa/reset-requests`` (public): phone-lost request.
- ``POST /sa-mfa/disable-requests`` (authed SA, self): ask a peer
  to confirm turning my MFA off.
- ``GET /sa-mfa/requests`` (SA-only): pending requests.
- ``POST /sa-mfa/requests/{id}/approve|reject`` (SA-only, never
  self): peer confirmation.
- ``POST /sa-mfa/users/{id}/disable`` (SA-only, another SA):
  turn another SA's MFA off directly (audited).

No printed backup codes, no email OTP anywhere here — email is
notices only. MFA config problems fail closed (503).
"""

import logging
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core import security
from app.core.dependencies import RoleChecker, get_current_user
from app.core.password_policy import get_password_policy, validate_password_strength
from app.database.connection import get_db
from app.modules.auth import sa_mfa
from app.modules.auth.models import AuthSession, SAMfaRequest
from app.modules.auth.router import cookie_secure_for_request, limiter
from app.modules.auth.service import AuthService
from app.modules.departments.models import UserDepartment
from app.modules.users import password_repo
from app.modules.users.models import Role, User

logger = logging.getLogger(__name__)

router = APIRouter()
super_admin_checker = RoleChecker(["Super Admin"])

GENERIC_RECOVERY_FAILURE = "Invalid email or authenticator code."
GENERIC_REQUEST_RECEIVED = "Request received. Another Super Admin will review it."


async def _load_user_with_role(db: AsyncSession, user_id: UUID) -> User | None:
    result = await db.execute(
        select(User)
        .options(joinedload(User.role))
        .where(User.id == user_id, User.is_deleted == False)  # noqa: E712
    )
    return result.scalars().first()


async def _require_mfa_target(db: AsyncSession, user_id: UUID) -> User:
    """Load the target of an SA-approved MFA action (2026-11-06).

    The target may be a Super Admin (peer reset/disable as before)
    or an enrolled Admin/HR user (optional MFA recovery). The GATE
    is unchanged — only SAs reach these endpoints — but the target
    is no longer SA-only.
    """
    user = await _load_user_with_role(db, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Account not found.")
    if not sa_mfa.is_mfa_enrollable(user):
        raise HTTPException(status_code=403, detail="MFA is not available for this account.")
    return user


async def _resolve_request(db: AsyncSession, request_id: UUID) -> SAMfaRequest:
    result = await db.execute(select(SAMfaRequest).where(SAMfaRequest.id == request_id))
    req = result.scalars().first()
    if not req:
        raise HTTPException(status_code=404, detail="Request not found.")
    if req.status != "PENDING":
        raise HTTPException(status_code=400, detail="Request already resolved.")
    return req


async def _clear_mfa_and_notify(
    db: AsyncSession,
    target: User,
    *,
    audit_action: str,
    via: str,
    actor: User,
    confirmed_by: UUID | None = None,
) -> int:
    """Clear MFA + revoke ALL target sessions + audit + notice.

    The actor IS the confirmer on the peer-confirm path (the target
    can never approve their own request); confirmed_by records that
    explicitly in the audit details.
    """
    await sa_mfa.clear_totp_for_user(db, target.id)
    revoked = await sa_mfa.revoke_all_sessions(db, target.id)
    details: dict[str, object] = {"via": via, "sessions_revoked": revoked}
    if confirmed_by is not None:
        details["confirmed_by"] = str(confirmed_by)
    await sa_mfa.audit_mfa(
        db,
        actor_id=actor.id,
        action=audit_action,
        target_user_id=target.id,
        details=details,
    )
    await sa_mfa.send_notice_best_effort(
        target.email,
        "Authenticator MFA changed",
        "Your authenticator MFA was turned off. Sign in with your password "
        "and set up the authenticator again at your next login.",
    )
    return revoked


# ---------------------------------------------------------------------------
# Enrollment (first login)
# ---------------------------------------------------------------------------


@router.post("/sa-mfa/setup")
async def setup_totp(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(super_admin_checker),
):
    """Start (or restart an unconfirmed) TOTP enrollment for this SA."""
    try:
        if await sa_mfa.has_confirmed_totp(db, current_user.id):
            raise HTTPException(status_code=400, detail="MFA is already enrolled.")
        secret = sa_mfa.generate_secret()
        encrypted = sa_mfa.encrypt_secret(secret)
    except sa_mfa.MFAConfigError:
        raise HTTPException(
            status_code=503, detail="Authenticator setup is not available right now."
        ) from None
    row = await sa_mfa.get_secret_row(db, current_user.id)
    if row is None:
        row = sa_mfa.SATotpSecret(
            user_id=current_user.id,
            secret_encrypted=encrypted,
            is_confirmed=False,
        )
        db.add(row)
    else:
        row.secret_encrypted = encrypted
        row.is_confirmed = False
        row.confirmed_at = None
    await db.commit()
    return {
        "otpauth_url": sa_mfa.otpauth_url(secret, current_user.email),
        "manual_key": secret,
        "message": "Scan the QR code with Google Authenticator, then confirm with the current code.",
    }


@router.post("/sa-mfa/confirm")
async def confirm_totp(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(super_admin_checker),
):
    """Prove the first code — only then is MFA actually on."""
    row = await sa_mfa.get_secret_row(db, current_user.id)
    if row is None or row.is_confirmed:
        raise HTTPException(
            status_code=400,
            detail="Run setup first." if row is None else "MFA is already enrolled.",
        )
    # Freeze (same as login): 5 wrong codes freeze TOTP verification
    # for 1 hour for this account only. A frozen code fails with the
    # DISTINCT 429 MFA_FROZEN error (frozen_until included) so the
    # Frontend can show "1 hour, try again" — wrong codes keep the
    # generic 400.
    frozen_until = await sa_mfa.is_totp_frozen(db, current_user.id)
    if frozen_until is not None:
        raise sa_mfa.frozen_error(frozen_until)
    try:
        secret = sa_mfa.decrypt_secret(row.secret_encrypted)
        code_ok = sa_mfa.verify_code(secret, payload.get("code"))
    except sa_mfa.MFAConfigError:
        raise HTTPException(
            status_code=503, detail="Authenticator verification is not available right now."
        ) from None
    if not code_ok:
        await sa_mfa.record_wrong_totp(db, current_user.id, source="MFA confirm")
        await db.commit()
        raise HTTPException(status_code=400, detail="Invalid authenticator code.")
    await sa_mfa.clear_totp_attempts(db, current_user.id)
    row.is_confirmed = True
    row.confirmed_at = sa_mfa.utcnow()
    await sa_mfa.audit_mfa(
        db,
        actor_id=current_user.id,
        action="MFA_ENABLED",
        target_user_id=current_user.id,
        details={},
    )
    await db.commit()
    await sa_mfa.send_notice_best_effort(
        current_user.email,
        "Authenticator MFA enrolled",
        "Authenticator MFA is now on for your Super Admin account.",
    )
    return {"message": "Authenticator MFA is now on."}


@router.get("/sa-mfa/status")
async def totp_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(super_admin_checker),
):
    enrolled = await sa_mfa.has_confirmed_totp(db, current_user.id)
    pending = await sa_mfa.pending_request(db, current_user.id)
    return {
        "enrolled": enrolled,
        "setup_required": not enrolled,
        "pending_request_kind": pending.kind if pending else None,
    }


@router.get("/sa-mfa/key-status")
async def totp_key_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(super_admin_checker),
):
    """Key-rotation status (SA-only): which key each SA secret needs.

    Use it to finish a rotation: while TOTP_ENCRYPTION_KEY_PREVIOUS
    is set, secrets_on_previous_key counts the secrets still on the
    old key (each SA login moves one to the new key). When it reaches
    0 and secrets_undecryptable is 0, rotation is complete — unset
    the previous key and restart. Any undecryptable secret means a
    key was changed WITHOUT setting the previous key; those SAs need
    break-glass to re-enroll. Only counts and key fingerprints are
    returned — never a secret, never a key.
    """
    try:
        return await sa_mfa.key_rotation_status(db)
    except sa_mfa.MFAConfigError:
        raise HTTPException(
            status_code=503, detail="Authenticator verification is not available right now."
        ) from None


# ---------------------------------------------------------------------------
# Recovery: TOTP re-entry (logged out / password-locked)
# ---------------------------------------------------------------------------


@router.post("/sa-mfa/recover")
@limiter.limit("5/minute")
async def recover_with_totp(
    request: Request,
    response: Response,
    payload: dict,
    db: AsyncSession = Depends(get_db),
):
    """Re-enter with email + current authenticator code.

    One generic failure for every failure case (unknown email,
    non-SA, inactive, no MFA, frozen, wrong code, replayed code) —
    the caller learns nothing about the account. A successful
    recovery consumes its step (same mechanism as login), so the
    code cannot be replayed for a login or another recovery inside
    its window; a replay fails like any other failure and does not
    feed the freeze counter. On success: password lockout is
    cleared, all other sessions are revoked, and the new session
    is marked via_recovery (one password reset, no old password,
    then the flag clears).
    """
    email = (payload.get("email") or "").strip().lower()
    code = payload.get("code") or ""
    client_ip = request.client.host if request.client else "Unknown"
    user_agent = request.headers.get("user-agent", "Unknown")[:255]
    failure = HTTPException(status_code=401, detail=GENERIC_RECOVERY_FAILURE)

    user = await AuthService._find_user_for_authentication(db, email)
    if (
        not user
        or not user.is_active
        or user.is_deleted
        or not sa_mfa.is_super_admin(user)
    ):
        raise failure
    secret_row = await sa_mfa.confirmed_secret(db, user.id)
    if secret_row is None:
        raise failure
    try:
        if await sa_mfa.is_totp_frozen(db, user.id) is not None:
            raise failure
        secret, key_label = sa_mfa.decrypt_secret_with_key(
            secret_row.secret_encrypted
        )
        step = sa_mfa.matching_step(secret, code)
    except sa_mfa.MFAConfigError:
        raise HTTPException(
            status_code=503, detail="Authenticator verification is not available right now."
        ) from None
    if step is None:
        await sa_mfa.record_wrong_totp(db, user.id, source="authenticator recovery")
        await db.commit()
        raise failure
    # Strict no-reuse, same as login: a consumed step fails with
    # the same generic failure and does not feed the freeze counter.
    if not await sa_mfa.consume_totp_step(db, user.id, step):
        raise failure

    was_locked = bool(user.is_locked)
    await sa_mfa.clear_totp_attempts(db, user.id)
    # Key rotation (2026-11-06): same lazy migration as login — a
    # secret that still needed the previous key moves to the current
    # key now that its code was fully accepted.
    sa_mfa.reencrypt_if_previous_key(secret_row, secret, key_label)
    user.failed_login_attempts = 0
    user.is_locked = False
    user.locked_until = None
    user.must_change_password = True
    revoked = await sa_mfa.revoke_other_sessions(db, user.id)
    await sa_mfa.audit_mfa(
        db,
        actor_id=user.id,
        action="SA_SESSIONS_REVOKED_ON_RECOVERY",
        target_user_id=user.id,
        details={"sessions_revoked": revoked},
    )
    await db.commit()
    auth_result = await AuthService.issue_authenticated_session(
        db, user, client_ip, user_agent, False, audit_action="LOGIN", via_recovery=True
    )
    await sa_mfa.audit_mfa(
        db,
        actor_id=user.id,
        action="SA_RECOVERY_LOGIN",
        target_user_id=user.id,
        details={"path": "totp", "lockout_bypassed": was_locked},
    )
    await db.commit()
    response.set_cookie(
        key="access_token", value=auth_result["access_token"], httponly=True,
        secure=cookie_secure_for_request(request), samesite="lax"
    )
    response.set_cookie(
        key="refresh_token", value=auth_result["refresh_token"], httponly=True,
        secure=cookie_secure_for_request(request), samesite="lax"
    )
    await sa_mfa.send_notice_best_effort(
        user.email,
        "Super Admin account recovered with authenticator",
        "Your Super Admin account was recovered with an authenticator code. "
        "All other sessions were signed out.",
    )
    return auth_result


@router.post("/sa-mfa/recover-available")
@limiter.limit("5/minute")
async def recover_available(
    request: Request,
    payload: dict,
    db: AsyncSession = Depends(get_db),
):
    """Should the login page offer "Recover with Authenticator"?

    The link is only meaningful for an account that actually has
    an Authenticator linked — an unenrolled SA clicking it lands
    on a dead end. The Frontend asks here (with the email the user
    typed) and hides the link unless this answers True.

    Oracle trade-off, by design: the answer is True ONLY for an
    enrolled Super Admin, and False — same shape, no detail — for
    a nonexistent email, a non-SA, an inactive/deleted account,
    and an unenrolled SA alike. So a passwordless probe can tell
    an enrolled SA's email apart from everything else, but it
    cannot tell a real-but-unenrolled account from a made-up one.
    The 5/minute rate limit slows enumeration, and the enrolled-SA
    set is tiny (≥2) and already known to staff. Security weighs
    this on the gate. The TOTP freeze and the password lockout are
    deliberately ignored here — both are temporary, and recovery
    clears the lockout.
    """
    email = (payload.get("email") or "").strip().lower()
    user = await AuthService._find_user_for_authentication(db, email)
    available = (
        user is not None
        and user.is_active
        and not user.is_deleted
        and sa_mfa.is_super_admin(user)
        and await sa_mfa.has_confirmed_totp(db, user.id)
    )
    return {"recover_available": available}


@router.post("/sa-mfa/break-glass")
@limiter.limit("5/minute")
async def break_glass_reset(
    request: Request,
    payload: dict,
    db: AsyncSession = Depends(get_db),
):
    """Owner-controlled MFA reset for the key-lost deadlock (2026-11-06).

    When the TOTP encryption key is lost entirely, every SA secret is
    undecryptable: login and recover both 503, and peer-SA reset needs
    an SA session — which needs TOTP. This endpoint breaks that circle
    without manual SQL: it takes the SA's email + password PLUS the
    break-glass token (SA_MFA_BREAK_GLASS_TOKEN, a manually set server
    env value held by the owner). All three must be right; every
    failure answers with the same generic 401 so nothing about the
    account leaks, and the endpoint 503s when no token is configured.
    On success it turns the SA's MFA off, clears any password lockout,
    revokes all their sessions, audits the reset, and notifies the SA
    plus the other SAs — the SA then signs in with password only and
    re-enrolls. It is the owner-controlled equivalent of a peer reset:
    the token holder is the owner, and the token alone (without the
    account password) is useless.
    """
    if not sa_mfa.break_glass_configured():
        raise HTTPException(
            status_code=503, detail="Authenticator break-glass recovery is not available right now."
        )
    email = (payload.get("email") or "").strip().lower()
    password = payload.get("password") or ""
    token = payload.get("break_glass_token") or ""
    failure = HTTPException(
        status_code=401, detail="Invalid email, password, or break-glass token."
    )
    user = await AuthService._find_user_for_authentication(db, email)
    if (
        not user
        or not user.is_active
        or user.is_deleted
        or not sa_mfa.is_super_admin(user)
    ):
        raise failure
    if not await sa_mfa.has_confirmed_totp(db, user.id):
        raise failure
    if not sa_mfa.verify_break_glass_token(token):
        raise failure
    password_ok = await run_in_threadpool(
        security.verify_password, password, user.hashed_password
    )
    if not password_ok:
        raise failure
    # The SA just proved their password, so a password lockout no
    # longer serves a purpose either — clear it like recovery does.
    user.failed_login_attempts = 0
    user.is_locked = False
    user.locked_until = None
    await _clear_mfa_and_notify(
        db,
        user,
        audit_action="SA_MFA_BREAK_GLASS_RESET",
        via="break-glass",
        actor=user,
    )
    await db.commit()
    logger.warning("SA MFA break-glass reset used for %s", user.email)
    for peer_email in await sa_mfa.other_active_sa_emails(db, user.id):
        await sa_mfa.send_notice_best_effort(
            peer_email,
            "Authenticator MFA turned off by break-glass recovery",
            f"A Super Admin ({user.email}) had authenticator MFA turned off "
            "through break-glass recovery. If this was not expected, "
            "change the break-glass token immediately.",
        )
    return {"message": "Authenticator MFA turned off. Sign in with your password and set it up again."}


@router.post("/sa-mfa/break-glass-reset-password")
@limiter.limit("5/minute")
async def break_glass_reset_password(
    request: Request,
    payload: dict,
    db: AsyncSession = Depends(get_db),
):
    """Owner-token password reset for an UNENROLLED SA (2026-11-13).

    The lockout trap: an SA who never enrolled in Authenticator and
    forgets the password has no way back — break-glass needs the
    CURRENT password, recover needs a TOTP code, and peer reset
    needs another SA to act. This endpoint closes that hole with
    no peer needed: email + break-glass token + new password, no
    current password, no TOTP. The token is the owner-held
    emergency credential; this is exactly what it is for.

    Scope is deliberately narrow: ONLY an SA with NO confirmed
    TOTP secret is served. An enrolled SA is refused with the same
    generic 401 — they already have recover (email + code) — so
    the token can never bypass an enrolled account's TOTP. MFA is
    not touched here at all, and the existing break-glass MFA
    reset is unchanged. Strength is checked FIRST (before any
    account lookup, so its 400 leaks nothing); history is checked
    after the token verifies, like the peer reset. On success the
    password lockout is cleared (the SA may be locked from wrong
    guesses), all sessions are revoked, the reset is audited, the
    SA and the other SAs are emailed, and the caller is told to
    rotate the token after use.
    """
    if not sa_mfa.break_glass_configured():
        raise HTTPException(
            status_code=503, detail="Authenticator break-glass recovery is not available right now."
        )
    new_password = payload.get("new_password") or ""
    if payload.get("confirm_new_password") is not None and payload["confirm_new_password"] != new_password:
        raise HTTPException(status_code=400, detail="New password confirmation does not match.")
    validate_password_strength(new_password, **(await get_password_policy(db)))
    email = (payload.get("email") or "").strip().lower()
    token = payload.get("break_glass_token") or ""
    failure = HTTPException(
        status_code=401, detail="Invalid email, break-glass token, or account state."
    )
    user = await AuthService._find_user_for_authentication(db, email)
    if (
        not user
        or not user.is_active
        or user.is_deleted
        or not sa_mfa.is_super_admin(user)
    ):
        raise failure
    # Enrolled SAs recover with their code, never with the token.
    if await sa_mfa.has_confirmed_totp(db, user.id):
        raise failure
    if not sa_mfa.verify_break_glass_token(token):
        raise failure
    if not await password_repo.check_password_history(db, user.id, new_password):
        raise HTTPException(
            status_code=400, detail="You cannot reuse any of your last 5 passwords. Please choose a new password."
        )
    hashed = await run_in_threadpool(security.get_password_hash, new_password)
    user.hashed_password = hashed
    user.local_password_enabled = True
    user.must_change_password = False
    user.password_changed_at = datetime.now(UTC).replace(tzinfo=None)
    # The SA may be password-locked from wrong guesses — the reset
    # proves ownership via the owner token, so the lockout goes.
    user.failed_login_attempts = 0
    user.is_locked = False
    user.locked_until = None
    await password_repo.add_password_history(db, user.id, hashed, commit=False)
    revoked = await sa_mfa.revoke_all_sessions(db, user.id)
    await sa_mfa.audit_mfa(
        db,
        actor_id=user.id,
        action="SA_BREAK_GLASS_PASSWORD_RESET",
        target_user_id=user.id,
        details={"via": "break-glass-password-reset", "sessions_revoked": revoked},
    )
    await db.commit()
    logger.warning("SA password break-glass reset used for %s", user.email)
    await sa_mfa.send_notice_best_effort(
        user.email,
        "Super Admin password reset by break-glass recovery",
        "Your Super Admin password was reset through break-glass "
        "recovery. All sessions were signed out. If this was not "
        "expected, change the break-glass token immediately.",
    )
    for peer_email in await sa_mfa.other_active_sa_emails(db, user.id):
        await sa_mfa.send_notice_best_effort(
            peer_email,
            "Super Admin password reset by break-glass recovery",
            f"A Super Admin ({user.email}) had their password reset "
            "through break-glass recovery. If this was not expected, "
            "change the break-glass token immediately.",
        )
    return {
        "message": "Password reset. Sign in with your new password. "
        "Rotate the break-glass token after use."
    }


@router.post("/sa-mfa/reset-password")
async def reset_password_via_recovery(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """One-time password reset for a via_recovery session only.

    The session flag clears on use, so this cannot be replayed.
    No old password is needed — the TOTP recovery already proved
    identity — but strength + last-5 history rules still apply.
    """
    result = await db.execute(
        select(AuthSession).where(
            AuthSession.user_id == current_user.id,
            AuthSession.via_recovery == True,  # noqa: E712
            AuthSession.revoked_at.is_(None),
        )
    )
    recovery_session = result.scalars().first()
    if recovery_session is None:
        raise HTTPException(
            status_code=403, detail="This reset is only available after an authenticator recovery login."
        )
    new_password = payload.get("new_password") or ""
    if payload.get("confirm_new_password") is not None and payload["confirm_new_password"] != new_password:
        raise HTTPException(status_code=400, detail="New password confirmation does not match.")
    validate_password_strength(new_password, **(await get_password_policy(db)))
    if not await password_repo.check_password_history(db, current_user.id, new_password):
        raise HTTPException(
            status_code=400, detail="You cannot reuse any of your last 5 passwords. Please choose a new password."
        )
    hashed = await run_in_threadpool(security.get_password_hash, new_password)
    current_user.hashed_password = hashed
    current_user.local_password_enabled = True
    current_user.must_change_password = False
    current_user.password_changed_at = datetime.now(UTC).replace(tzinfo=None)
    recovery_session.via_recovery = False
    await password_repo.add_password_history(db, current_user.id, hashed, commit=False)
    revoked = await sa_mfa.revoke_other_sessions(db, current_user.id, keep_session_id=recovery_session.id)
    await sa_mfa.audit_mfa(
        db,
        actor_id=current_user.id,
        action="PASSWORD_CHANGED",
        target_user_id=current_user.id,
        details={"via_recovery": True, "sessions_revoked": revoked},
    )
    await db.commit()
    return {"message": "Password reset. Other sessions were signed out."}


# ---------------------------------------------------------------------------
# Peer-confirmed requests (RESET = phone lost, DISABLE = turn MFA off)
# ---------------------------------------------------------------------------


@router.post("/sa-mfa/reset-requests")
@limiter.limit("5/minute")
async def request_mfa_reset(
    request: Request,
    payload: dict,
    db: AsyncSession = Depends(get_db),
):
    """Public phone-lost request. Always the same generic reply —
    whether the email is an SA, already has a pending request, or
    does not exist at all, the caller cannot tell."""
    email = (payload.get("email") or "").strip().lower()
    user = await AuthService._find_user_for_authentication(db, email)
    if (
        user
        and user.is_active
        and not user.is_deleted
        and sa_mfa.is_super_admin(user)
        and await sa_mfa.has_confirmed_totp(db, user.id)
        and await sa_mfa.pending_request(db, user.id) is None
    ):
        db.add(SAMfaRequest(user_id=user.id, kind="RESET", status="PENDING"))
        await sa_mfa.audit_mfa(
            db,
            actor_id=user.id,
            action="SA_MFA_RESET_REQUESTED",
            target_user_id=user.id,
            details={},
        )
        await db.commit()
        for peer_email in await sa_mfa.other_active_sa_emails(db, user.id):
            await sa_mfa.send_notice_best_effort(
                peer_email,
                "Authenticator reset requested",
                f"A Super Admin ({user.email}) requested an authenticator reset. "
                "Review the pending request before confirming.",
            )
    return {"message": GENERIC_REQUEST_RECEIVED}


@router.post("/sa-mfa/disable-requests")
async def request_own_mfa_disable(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(super_admin_checker),
):
    """An SA asks a peer to confirm turning their own MFA off.

    Own-MFA disable is never self-approved — same rule as reset.
    (To turn ANOTHER SA's MFA off directly, use
    POST /sa-mfa/users/{id}/disable instead.)
    """
    if not await sa_mfa.has_confirmed_totp(db, current_user.id):
        raise HTTPException(status_code=400, detail="MFA is not enrolled.")
    if await sa_mfa.pending_request(db, current_user.id) is not None:
        raise HTTPException(status_code=400, detail="A request is already pending.")
    db.add(SAMfaRequest(user_id=current_user.id, kind="DISABLE", status="PENDING"))
    await sa_mfa.audit_mfa(
        db,
        actor_id=current_user.id,
        action="SA_MFA_DISABLE_REQUESTED",
        target_user_id=current_user.id,
        details={},
    )
    await db.commit()
    return {"message": GENERIC_REQUEST_RECEIVED}


@router.get("/sa-mfa/requests")
async def list_mfa_requests(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(super_admin_checker),
):
    result = await db.execute(
        select(SAMfaRequest).where(SAMfaRequest.status == "PENDING")
    )
    rows = []
    for req in result.scalars().all():
        target = await _load_user_with_role(db, req.user_id)
        rows.append(
            {
                "id": str(req.id),
                "user_id": str(req.user_id),
                "email": target.email if target else None,
                "kind": req.kind,
                "status": req.status,
                "requested_at": req.created_at.isoformat() if req.created_at else None,
            }
        )
    return rows


@router.post("/sa-mfa/requests/{request_id}/approve")
async def approve_mfa_request(
    request_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(super_admin_checker),
):
    """Peer confirmation. The target can never approve their own
    request — that is the whole point of the peer rule."""
    req = await _resolve_request(db, request_id)
    if req.user_id == current_user.id:
        raise HTTPException(
            status_code=403, detail="You cannot confirm your own MFA request. Another Super Admin must confirm it."
        )
    target = await _require_mfa_target(db, req.user_id)
    req.status = "APPROVED"
    req.resolved_at = sa_mfa.utcnow()
    req.resolved_by = current_user.id
    # The RESET action names the SA flow for SA targets (unchanged);
    # an Admin/HR target gets the neutral name instead.
    if req.kind == "RESET":
        audit_action = (
            "SA_MFA_RESET_CONFIRMED"
            if sa_mfa.is_super_admin(target)
            else "MFA_RESET_CONFIRMED"
        )
    else:
        audit_action = "MFA_DISABLED"
    await _clear_mfa_and_notify(
        db,
        target,
        audit_action=audit_action,
        via="peer-confirm",
        actor=current_user,
        confirmed_by=current_user.id,
    )
    await db.commit()
    return {"message": "MFA turned off. The account signs in with password only until it enrolls again."}


@router.post("/sa-mfa/requests/{request_id}/reject")
async def reject_mfa_request(
    request_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(super_admin_checker),
):
    req = await _resolve_request(db, request_id)
    if req.user_id == current_user.id:
        raise HTTPException(
            status_code=403, detail="You cannot resolve your own MFA request. Another Super Admin must review it."
        )
    await _require_mfa_target(db, req.user_id)
    req.status = "REJECTED"
    req.resolved_at = sa_mfa.utcnow()
    req.resolved_by = current_user.id
    await sa_mfa.audit_mfa(
        db,
        actor_id=current_user.id,
        action="SA_MFA_REQUEST_REJECTED",
        target_user_id=req.user_id,
        details={"kind": req.kind},
    )
    await db.commit()
    return {"message": "Request rejected. MFA is unchanged."}


@router.post("/sa-mfa/users/{user_id}/disable")
async def disable_other_sa_mfa(
    user_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(super_admin_checker),
):
    """Turn ANOTHER account's MFA off directly — an audited SA action.

    The target may be another SA or an enrolled Admin/HR user
    (2026-11-06). Own MFA can never be disabled this way; use a
    disable-request (peer confirm) for that.
    """
    if user_id == current_user.id:
        raise HTTPException(
            status_code=403, detail="Use a disable request for your own MFA — a peer must confirm it."
        )
    target = await _require_mfa_target(db, user_id)
    if not await sa_mfa.has_confirmed_totp(db, target.id):
        raise HTTPException(status_code=400, detail="MFA is not enrolled for this account.")
    await _clear_mfa_and_notify(
        db, target, audit_action="MFA_DISABLED", via="direct", actor=current_user
    )
    await db.commit()
    return {"message": "MFA turned off for that account. It signs in with password only until it enrolls again."}
