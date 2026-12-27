# Backend Rules — Shwe Min Thar KPI

Our own standards for the FastAPI backend. Short, practical, enforced in review.

## Structure
- One module per domain under `app/modules/<domain>/` (router, service, models, schemas).
- Routers stay thin: permission check, call service, return response.
- Business rules live in services/engine, never in templates or JS.
- Shared helpers in `app/core/` (cache, dependencies, normalize, timezone).
- Single source of truth: headers, permission codes, category names defined once.

## Transactions
- One request = one transaction. Commit once at the end.
- Multi-step writes (assignment replace, batch review, import apply) are atomic.
- On error: rollback, then raise a plain user-safe error.
- Never commit while holding an advisory lock (scheduler/seed pattern).

## Errors
- 400 validation (plain reason), 401 session expired, 403 no permission,
  404 not found (also for hidden records — no existence leak),
  409 conflict/stale preview, 422 malformed input, 429 rate limit,
  500 server error with exception TYPE only, never raw detail/SQL/paths.
- Frontend must show the real reason, never generic "failed".

## Timeout / retry
- Frontend dashboard timeout 45s (Neon latency), partial data over blank page.
- Cache-aside Redis, scope-fingerprint keys, fail-open when Redis down.
- Stampede lock on cache miss; writes purge affected prefixes.
- Upload jobs: async 202 + poll; stuck RUNNING reclaim 15min, max 3 attempts.
- Idempotency-Key on upload submit; preview_hash on import confirm (stale = 409).

## Security gates
- Permission check server-side on every endpoint; UI hiding is not security.
- SA hidden from non-SA on every surface; direct access = 404.
- No PR without Cyber Security PASS. Merge only when all checks green.

## Refactor standard
- Clean Architecture, SOLID, DRY, KISS.
- Behavior tests over source-string tests.
- Shared-helper change = test its consumers.
- Full related suite before handoff; state exact counts.
- No manual SQL on any database. Backup snapshot before permanent delete.
