# API Standards — Shwe Min Thar KPI

Base: `/api/v1`. JSON. Auth: session cookie + CSRF header on writes.

## Pagination
- `offset` (default 0) + `limit` (default 100, max 500).
- Legacy `skip` accepted as alias of `offset` during transition.
- List endpoints return arrays; counts in headers where needed.

## Errors
- `{ "detail": "plain reason" }` — 400/401/403/404/409/422/429/500.
- 500 detail carries exception type only.

## Caching
- Read-heavy lists cached 30–60s, scope-fingerprint keys, fail-open.
- Writes purge affected prefixes; permission/score data never stale.

## Rate limits
- Login 5/min, template download 60/min, upload 3/min, preview 10/min.

## Lint (light)
- Spectral ruleset `.spectral.yaml`: operation summary + error responses.
- CI runs spectral lint on the OpenAPI export when available; warnings only.
