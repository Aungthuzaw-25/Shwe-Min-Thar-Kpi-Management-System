import asyncio
import gzip
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from urllib.parse import urlencode, urlparse

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from redis.asyncio import from_url as redis_from_url

# 🌟 Rate Limiter imports
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.middleware.base import BaseHTTPMiddleware

# Background Jobs & Scheduler
from app.background_jobs.scheduler import start_scheduler
from app.core.config import settings
from app.database.bootstrap import bootstrap_initial_super_admin
from app.database.connection import engine
from app.middleware.logging_middleware import RequestLoggingMiddleware
from app.models.system import LogLevel
from app.modules.activity_router import router as activity_router
from app.modules.auth.profile_router import account_router

# Backend API Routers (DDD Modules)
from app.modules.auth.profile_router import router as auth_profile_router
from app.modules.auth.router import router as auth_router
from app.modules.auth.sa_mfa_router import router as sa_mfa_router
from app.modules.auth.user_mfa_router import router as user_mfa_router
from app.modules.departments.router import router as dept_router
from app.modules.kpi import upload_router
from app.modules.kpi.action_plan_router import router as action_plan_router
from app.modules.kpi.assignment_router import router as kpi_assignment_router
from app.modules.kpi.dashboard_router import (
    admin_router as admin_dashboard_api_router,
)
from app.modules.kpi.dashboard_router import (
    superadmin_router as superadmin_dashboard_api_router,
)
from app.modules.kpi.dashboard_router import (
    unified_router as unified_dashboard_api_router,
)
from app.modules.kpi.period_router import router as kpi_period_router
from app.modules.kpi.router import router as kpi_router
from app.modules.notifications.router import router as notifications_router
from app.modules.system.retention_router import router as retention_router
from app.modules.system.router import router as system_router
from app.modules.system.rum import router as rum_router
from app.modules.system.whats_new_router import router as whats_new_router
from app.modules.targets.router import router as targets_router
from app.modules.tasks.router import router as tasks_router
from app.modules.users.permission_router import router as permission_router
from app.modules.users.position_router import router as position_router
from app.modules.users.router import router as user_router
from app.services.system_log_service import record_system_log

# NOTE (2026-11-06): the FastAPI-side page routers (app/web/*,
# Jinja2 templates) were removed — pages are served only by the
# Express/Nunjucks web tier through the proxy (local) / proxy service
# (Railway). The API tier keeps /api/*, /health, /static, / and the
# auth/session behaviour below.

# The API server runs under uvicorn/gunicorn, which configure only their
# own loggers — the root logger has no handler, so every app INFO line was
# silently lost (including the RUM beacon line, which IS that endpoint's
# whole purpose: log-only telemetry). Same one-line pattern as the
# scheduler runner (app/background_jobs/runner.py). basicConfig is a
# no-op when the root logger already has handlers (e.g. pytest's logging
# plugin), so test runs are unaffected.
logging.basicConfig(level=logging.INFO)

logger = logging.getLogger("app.main")
API_V1_PREFIX = "/api/v1"
API_V1_KPI_PREFIX = f"{API_V1_PREFIX}/kpi"

# ==============================================================================
# 🌟 0. ENVIRONMENT & SECURITY SETUP
# ==============================================================================
# Evaluate production status early so it can be used during FastAPI instantiation
IS_PRODUCTION = getattr(settings, "ENV", "development").lower() == "production"

# Ensure static/upload directories exist before any StaticFiles mount is created.
# This avoids import-time crashes when the app is loaded without the lifespan hook running.
os.makedirs("static/css", exist_ok=True)
os.makedirs("uploads", exist_ok=True)


# ==============================================================================
# 🌟 1. LIFESPAN CONTEXT MANAGER (Modern Replacement for on_event)
# ==============================================================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    # --- STARTUP LOGIC ---
    logger.info(f"🚀 Initializing {settings.PROJECT_NAME} (v{settings.VERSION})...")
    await record_system_log(
        LogLevel.INFO,
        "APPLICATION_STARTUP",
        "Application startup initiated",
        {"component": "application", "event": "startup"},
    )
    
    # Static & Upload Folders တည်ဆောက်ခြင်း
    os.makedirs("static/css", exist_ok=True)
    os.makedirs("uploads", exist_ok=True)

    await bootstrap_initial_super_admin()
    oauth_redis = None
    if settings.OAUTH_ENABLED and settings.REDIS_URL:
        oauth_redis = redis_from_url(
            settings.REDIS_URL,
            decode_responses=True,
            # Same bounds as the app cache client (app.core.cache): an
            # OAuth flow must fail fast, never hang, on a stalled Redis.
            socket_connect_timeout=0.5,
            socket_timeout=1.0,
        )
        try:
            await oauth_redis.ping()
        except Exception:
            await oauth_redis.aclose()
            oauth_redis = None
            logger.warning("OAuth Redis is unavailable; OAuth flows will fail closed.")
    app.state.oauth_redis = oauth_redis

    scheduler = None
    if settings.ENABLE_SCHEDULER and settings.RUN_SCHEDULER:
        scheduler = start_scheduler()
        logger.info("✅ Background Scheduler started successfully.")
    else:
        logger.info("Background Scheduler is disabled.")
    
    yield  # Application Running
    
    # --- SHUTDOWN LOGIC ---
    logger.info("🛑 Shutting down application...")
    await record_system_log(
        LogLevel.INFO,
        "APPLICATION_SHUTDOWN",
        "Application shutdown initiated",
        {"component": "application", "event": "shutdown"},
    )
    if scheduler:
        scheduler.shutdown(wait=False)
    if oauth_redis is not None:
        await oauth_redis.aclose()
    await engine.dispose()
    logger.info("✅ Database connections closed cleanly.")

# ==============================================================================
# 🌟 2. RATE LIMITER (Redis-Compatible for Multi-Worker Scaling)
# ==============================================================================
redis_url = getattr(settings, "REDIS_URL", None)


def _build_rate_limiter(redis_url: str | None) -> Limiter:
    if redis_url:
        # Fail open to in-memory counting when Redis is unreachable:
        # verified live (Round 2) that without this, a Redis outage
        # turns every rate-limited endpoint into a 500. With the
        # fallback the endpoint still answers and limits still apply,
        # counted per-process until Redis returns.
        return Limiter(
            key_func=get_remote_address,
            storage_uri=redis_url,
            in_memory_fallback_enabled=True,
        )
    return Limiter(key_func=get_remote_address)


limiter = _build_rate_limiter(redis_url)


# ==============================================================================
# 🚀 3. FASTAPI INSTANTIATION
# ==============================================================================
app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    lifespan=lifespan,
    # 🔴 ENTERPRISE SECURITY: Disable Swagger UI & OpenAPI schema in Production
    docs_url=None if IS_PRODUCTION else "/api/docs",
    redoc_url=None if IS_PRODUCTION else "/api/redoc",
    openapi_url=None if IS_PRODUCTION else "/api/openapi.json"
)

# Rate Limiter Exception Handler ချိတ်ဆက်ခြင်း
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        csp_nonce = secrets.token_urlsafe(16)
        request.state.csp_nonce = csp_nonce
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        )
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"
        if response.headers.get("content-type", "").startswith("text/html"):
            body_chunks = []
            async for chunk in response.body_iterator:
                body_chunks.append(chunk)
            body = b"".join(body_chunks)
            is_compressed = response.headers.get("content-encoding") == "gzip"
            if is_compressed:
                body = gzip.decompress(body)
            html = body.decode("utf-8")
            html = re.sub(
                r"<script(?![^>]*\bsrc=)([^>]*)>",
                rf'<script nonce="{csp_nonce}"\1>',
                html,
                flags=re.IGNORECASE,
            )
            html = re.sub(
                r"<style([^>]*)>",
                rf'<style nonce="{csp_nonce}"\1>',
                html,
                flags=re.IGNORECASE,
            )
            html = re.sub(
                r"\s(on(?:click|submit|change|keydown))\s*=\s*([\"'])((?:(?!\2).)*)\2",
                lambda match: f' data-csp-{match.group(1)}="{match.group(3)}"',
                html,
                flags=re.IGNORECASE,
            )
            body = html.encode("utf-8")
            if is_compressed:
                body = gzip.compress(body)
            response.headers["content-length"] = str(len(body))

            async def body_chunks():
                yield body

            response.body_iterator = body_chunks()
        storage_origins = ""
        if settings.S3_ENDPOINT:
            parsed_storage_endpoint = urlparse(settings.S3_ENDPOINT)
            if parsed_storage_endpoint.scheme and parsed_storage_endpoint.hostname:
                storage_origin = f"{parsed_storage_endpoint.scheme}://{parsed_storage_endpoint.hostname}"
                storage_origin += (
                    f":{parsed_storage_endpoint.port}"
                    if parsed_storage_endpoint.port
                    else ""
                )
                storage_origins += f" {storage_origin}"
        if not IS_PRODUCTION:
            storage_origins += " http://localhost:9000 http://minio:9000"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            f"script-src 'self' 'nonce-{csp_nonce}'; "
            f"style-src 'self' 'nonce-{csp_nonce}' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            f"img-src 'self' data: blob:{storage_origins}; "
            f"connect-src 'self'{storage_origins}; "
            "frame-ancestors 'none';"
        )
        return response


def _http_exception_handler(request: Request, exc: HTTPException):
    """Keep internal exception details out of production HTTP responses."""
    if exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
        logger.error(
            "HTTP %s while handling %s %s: %s",
            exc.status_code,
            request.method,
            request.url.path,
            exc.detail,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": "Internal server error."},
        )
    accept = request.headers.get("accept", "").lower()
    if (
        exc.status_code == status.HTTP_401_UNAUTHORIZED
        and "text/html" in accept
        and not request.url.path.startswith("/api/")
    ):
        return_path = request.url.path
        if (
            return_path.startswith("/")
            and not return_path.startswith("//")
            and "\\" not in return_path
            and not any(ord(character) < 32 for character in return_path)
            and not return_path.startswith(("/auth/login", "/auth/change-password"))
        ):
            query = urlencode({"session_expired": "true", "next": return_path})
        else:
            query = urlencode({"session_expired": "true"})
        return RedirectResponse(
            url=f"/auth/login?{query}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    if (
        exc.status_code == status.HTTP_403_FORBIDDEN
        and "text/html" in accept
        and not request.url.path.startswith("/api/")
    ):
        return HTMLResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content=(
                "<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">"
                "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
                "<title>Access denied</title><main style=\"max-width:32rem;margin:12vh auto;"
                "padding:2rem;font:16px/1.5 system-ui,sans-serif;color:#171717\">"
                "<h1>Access denied</h1><p>You can’t access this page right now. "
                "Your account may be locked or may not have permission.</p>"
                "<a href=\"/dashboard\">Return to your dashboard</a></main></html>"
            ),
        )
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


app.add_exception_handler(HTTPException, _http_exception_handler)


def _idempotent_replay_handler(request: Request, exc: Exception):
    """Return the stored first response for a duplicate submit."""
    from app.core.idempotency import REPLAYED_HEADER, IdempotentReplay

    assert isinstance(exc, IdempotentReplay)
    return JSONResponse(
        status_code=exc.status_code,
        content=exc.body,
        headers={REPLAYED_HEADER: "true"},
    )


from app.core.idempotency import IdempotentReplay as _IdempotentReplay

app.add_exception_handler(_IdempotentReplay, _idempotent_replay_handler)


class DashboardCacheInvalidationMiddleware(BaseHTTPMiddleware):
    """Purge cached dashboard summaries after any successful API write.

    The admin/superadmin dashboard summaries are cached for 60s
    (app.core.cache). Before this middleware nothing invalidated them
    on writes, so an approval or KPI edit could look unsaved for up to
    a minute. The purge is SCOPED (2026-11-06, F2) — only the
    dashboard groups the write can affect (see
    ``app.core.cache.dashboard_groups_for_path``): a task write
    purges everything except the monthly averages, a notification
    write purges only the superadmin-summary group (the only group
    that reads notifications), and anything unlisted purges every group,
    so current *and future* write paths stay fresh by default.
    Excluded: /api/v1/auth/* and /api/v1/account/* (login/logout/
    refresh/OAuth, profile and password changes never change
    dashboard numbers). Notifications created as a side effect of a
    covered write are covered too, because the triggering write is
    what purges.

    The purge is best-effort and fail-open (the cache helper never
    raises), runs as a background task so the write's response is not
    delayed, and the 60s TTL remains the backstop.
    """

    _MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
    # RUM beacon (2026-11-06): a successful POST here must NOT purge
    # the dashboard cache — one beacon fires per page load, so without
    # this exclusion every page load would bust every user's cached
    # dashboard summary.
    _EXCLUDED_PREFIXES = ("/api/v1/auth/", "/api/v1/account/", "/api/v1/system/rum")

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        if (
            request.method in self._MUTATING_METHODS
            and response.status_code < 400
            and request.url.path.startswith("/api/v1/")
            and not request.url.path.startswith(self._EXCLUDED_PREFIXES)
        ):
            from app.core.cache import (
                invalidate_dashboard_for_path,
                invalidate_reference_for_path,
            )

            async def _purge_for_write(path: str) -> None:
                await invalidate_dashboard_for_path(path)
                await invalidate_reference_for_path(path)

            task = asyncio.ensure_future(_purge_for_write(request.url.path))
            task.add_done_callback(self._log_purge_failure)
        return response

    @staticmethod
    def _log_purge_failure(task: "asyncio.Task[None]") -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:  # pragma: no cover - helper is fail-open
            logger.warning("Dashboard cache purge failed", exc_info=exc)


# ==============================================================================
# 🛡️ 4. SECURITY & PERFORMANCE MIDDLEWARES
# ==============================================================================

# A. GZip Compression (API Response Payload ကို ချုံ့ပေး၍ Speed မြန်စေသည်)
# Keep HTML rewrite work ahead of gzip so we do not decompress-and-recompress
# every page response just to inject the CSP nonce.
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(DashboardCacheInvalidationMiddleware)

from app.core.idempotency import (
    IdempotencyCompletionMiddleware as _IdempotencyCompletionMiddleware,
)

app.add_middleware(_IdempotencyCompletionMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=1000)

# B. Strict CORS Policy
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in settings.ALLOWED_ORIGINS.split(",")
    if origin.strip()
]

# C. Bank-Grade HTTP Security Headers & Content Security Policy (CSP)

# SecurityHeadersMiddleware is already registered above; keeping the single
# registration avoids duplicate HTML rewriting and redundant header writes.


class CSRFMiddleware(BaseHTTPMiddleware):
    """Protect cookie-authenticated state changes without blocking bearer clients."""

    SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
    COOKIE_SAMESITE = "lax"

    async def dispatch(self, request: Request, call_next):
        if request.method not in self.SAFE_METHODS:
            has_bearer = request.headers.get("authorization", "").lower().startswith("bearer ")
            csrf_cookie = request.cookies.get("csrf_token")
            csrf_header = request.headers.get("x-csrf-token")
            cookie_authenticated = bool(request.cookies.get("access_token"))
            exempt_login = request.url.path in {
                "/api/v1/auth/login",
                "/api/v1/auth/swagger-login",
                # SA TOTP recovery + phone-lost request are public
                # entry points (no session exists yet to CSRF with),
                # like /login; the peer-approve actions stay protected.
                "/api/v1/auth/sa-mfa/recover",
                "/api/v1/auth/sa-mfa/recover-available",
                "/api/v1/auth/sa-mfa/reset-requests",
                # TOTP break-glass (2026-11-06): same public entry
                # point shape as recover — a locked-out SA has no
                # session to CSRF with.
                "/api/v1/auth/sa-mfa/break-glass",
                # Break-glass password reset (2026-11-13): same
                # shape — the locked-out SA has no session, and
                # the owner token is the auth.
                "/api/v1/auth/sa-mfa/break-glass-reset-password",
                # Optional Admin/HR MFA reset request (2026-11-06):
                # same public entry point shape as the SA one.
                "/api/v1/auth/user-mfa/reset-requests",
                # RUM beacon (2026-11-06): log-only telemetry, no auth,
                # no state change. sendBeacon cannot send the CSRF
                # header, and the endpoint needs none — CSRF protection
                # is meaningless for an endpoint anyone may POST to
                # directly, so exempting it weakens nothing.
                "/api/v1/system/rum",
                # OAuth MFA challenge completion (2026-11-07): same
                # public entry point shape — no session exists yet
                # to CSRF with; the challenge token is the auth.
                "/api/v1/auth/oauth/mfa-verify",
            }
            if (
                cookie_authenticated
                and not has_bearer
                and not exempt_login
                and (
                    not csrf_cookie
                    or not csrf_header
                    or not secrets.compare_digest(
                        csrf_cookie, csrf_header
                    )
                )
            ):
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "CSRF validation failed."},
                )

        response = await call_next(request)
        if (
            not request.cookies.get("csrf_token")
            and not request.url.path.startswith("/static/")
        ):
            response.set_cookie(
                key="csrf_token",
                value=secrets.token_urlsafe(32),
                httponly=False,
                secure=IS_PRODUCTION or request.url.scheme == "https",
                samesite=self.COOKIE_SAMESITE,
                max_age=60 * 60 * 24,
            )
        return response


app.add_middleware(CSRFMiddleware)

# Register CORS last so it wraps the other middleware and can handle preflight
# requests and attach CORS headers to error responses.
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    # Only the headers this app's own clients actually send (2026-11-06
    # hygiene — was ["*"]): Authorization (Bearer API calls),
    # Content-Type (JSON bodies), X-CSRF-Token (static/js/csrf.js),
    # Accept (web/src/lib/backendClient.js), Idempotency-Key
    # (static/js/submit-key.js — merged into every form submit's
    # headers, and the backend idempotency guard expects it).
    # Origins stay the env allowlist and methods stay constrained.
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "Accept", "Idempotency-Key"],
)

# ==============================================================================
# 📂 5. STATIC FILES & STORAGE MOUNTING
# ==============================================================================
class CachedStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code == status.HTTP_200_OK:
            # Phase 5b asset bundles: hashed names embed their content hash,
            # so the file at a hashed URL can never change — cache it
            # forever. This branch must stay BEFORE the css/js/vendor branch
            # below (hashed bundle files live in css/). Unhashed files keep
            # their existing 7d/1h headers, so flag-off rendering is
            # unaffected. The 12-hex pattern matches exactly what
            # tools/build_asset_bundles.mjs emits; nothing else in static/
            # uses that shape (all source CSS names have a single dot).
            if re.fullmatch(r"css/[^/]+\.[0-9a-f]{12}\.css", path):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            elif path.startswith(("css/", "js/", "vendor/")):
                # Templates bust these URLs with ?v= version parameters (or the
                # files are rebuilt per deploy), so a long lifetime is safe and
                # repeat visits stop re-downloading the same bytes.
                response.headers["Cache-Control"] = (
                    "public, max-age=604800, stale-while-revalidate=86400"
                )
            else:
                response.headers["Cache-Control"] = "public, max-age=3600"
        return response


app.mount("/static", CachedStaticFiles(directory="static"), name="static")

# ==============================================================================
# 🔌 6. BACKEND API ROUTERS (Domain-Driven Design)
# ==============================================================================
app.include_router(auth_router, prefix="/api/v1/auth", tags=["Authentication"])
app.include_router(sa_mfa_router, prefix="/api/v1/auth", tags=["Authentication"])
app.include_router(user_mfa_router, prefix="/api/v1/auth", tags=["Authentication"])
app.include_router(auth_profile_router, prefix="/api/v1/auth", tags=["Account Profile"])
app.include_router(account_router, prefix="/api/v1/account", tags=["Account"])
app.include_router(dept_router, prefix="/api/v1/departments", tags=["Departments"])
app.include_router(user_router, prefix="/api/v1/users", tags=["Users"]) 
app.include_router(position_router, prefix=API_V1_PREFIX, tags=["Positions"])
app.include_router(permission_router, prefix=API_V1_PREFIX, tags=["Permissions"])
app.include_router(tasks_router, prefix="/api/v1/tasks", tags=["Tasks"])
app.include_router(kpi_router, prefix=API_V1_KPI_PREFIX, tags=["KPI"])
app.include_router(kpi_period_router, prefix=API_V1_KPI_PREFIX, tags=["KPI Periods"])
app.include_router(kpi_assignment_router, prefix=API_V1_KPI_PREFIX, tags=["KPI Assignments"])
app.include_router(action_plan_router, prefix=API_V1_KPI_PREFIX, tags=["KPI Action Plans"])
app.include_router(upload_router.router, prefix=API_V1_PREFIX, tags=["KPI Excel Uploads"])
app.include_router(targets_router, prefix="/api/v1/targets", tags=["Targets"])
app.include_router(superadmin_dashboard_api_router, prefix="/api/v1/superadmin/dashboard", tags=["Super Admin Dashboard"])
app.include_router(admin_dashboard_api_router, prefix="/api/v1/admin/dashboard", tags=["Admin Dashboard"])
app.include_router(unified_dashboard_api_router, prefix="/api/v1/dashboard", tags=["Unified Dashboard"])
app.include_router(notifications_router, prefix="/api/v1/notifications", tags=["Notifications"])
app.include_router(activity_router, prefix=API_V1_PREFIX)
app.include_router(system_router, prefix=API_V1_PREFIX, tags=["System Settings"])
app.include_router(rum_router, prefix=API_V1_PREFIX, tags=["System Settings"])
app.include_router(whats_new_router, prefix=API_V1_PREFIX, tags=["What's New"])
app.include_router(retention_router, prefix=API_V1_PREFIX, tags=["Retention"])

# ==============================================================================
# 🌐 7. ROOT & HEALTH CHECK ENDPOINTS
# ==============================================================================
@app.get("/", include_in_schema=False)
async def root():
    """အလိုအလျောက် Login Page သို့ ရောက်စေရန် Redirect ပြုလုပ်ခြင်း"""
    return RedirectResponse(url="/auth/login")

@app.get("/health", tags=["System"])
# @limiter.limit("20/minute")  # Disabled for test stability
async def health_check(request: Request):
    """
    Docker Health Check & Kubernetes Liveness Probe အတွက်
    Database connection ပါ တစ်ပါတည်း စစ်ဆေးပေးသော Health Check Endpoint
    """
    db_status = "healthy"
    try:
        from sqlalchemy import text
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as e:
        logger.exception("Database health check failed: %s", e)
        db_status = "unhealthy"

    status_code = status.HTTP_200_OK if db_status == "healthy" else status.HTTP_503_SERVICE_UNAVAILABLE
    # Public and unauthenticated by design (load-balancer / Railway /
    # Docker healthchecks only need the status code), so the body
    # carries no version or environment — those are deployment facts
    # an unauthenticated caller has no need for (2026-11-06 hygiene).
    return JSONResponse(
        status_code=status_code,
        content={
            "status": db_status,
            "project": settings.PROJECT_NAME,
        }
    )