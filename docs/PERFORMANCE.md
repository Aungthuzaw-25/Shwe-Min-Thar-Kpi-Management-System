# Performance — Shwe Min Thar KPI

## Principles (reviewed vs common async/perf repo patterns)
- Async everywhere (FastAPI + asyncpg); no sync DB calls in request path.
- Parallel fan-out on separate sessions (`gather_on_sessions`, 12-session cap).
- Bulk load over per-row queries (employment_as_of_bulk, assignment bulk).
- Memoize repeated resolution by targeting key (template download).
- Cache-aside Redis 30–60s, scope-fingerprint keys, stampede lock, fail-open.
- Writes purge cache prefixes; readers audited, not only writers.
- pool_pre_ping ON; statement_cache_size=0 for Neon pooler (required).
- Frontend timeout 45s dashboard; partial data over blank page.
- Progress indicator on slow actions (template download).

## Measured fixes
| Fix | Before | After |
|---|---|---|
| Template formula resolve | per-employee sequential queries | once per dept/level/position |
| Dashboard | 20s abort | 45s + partial |
| Users/formula/period lists | uncached Neon round-trip | 30–60s cache |

## Watch list
- Neon latency dominates cold loads; cache window is the lever.
- N+1 audit on new endpoints before merge (query count in tests).
- Health history snapshots in-memory ring (restart clears).
