# DB_OPS.md — Neon PostgreSQL operations rules (KPI project)

Owner: Database Agent. Companion: `DATA.md` (correctness + migration lint),
`pre-delete-backup-runbook.md`. **No manual SQL on any platform/database — ever.**
Console steps that need a human are prepared paste-ready for Zenn via Core.

## 1. Backup / PITR

| Layer | State / rule |
|---|---|
| Neon PITR (primary) | Zero-loss preferred stance. PITR restore drill is a **January 2027 deploy must** — not yet proven. |
| Branch snapshot before delete | **Standing rule:** before every permanent delete, Neon branch snapshot `backup-YYYYMMDD-HHMM-<what>` (runbook). No snapshot = no delete. |
| Retention lock | Hard delete of KPI history only after year end + full-year report downloaded + backup stamped (`yearly_retention`). |
| MinIO versioning | Production enablement pending Zenn (deploy must). |
| Restore test | A backup that was never restored is a hope, not a backup. Drill: restore PITR to a branch, point a scratch app at it, verify row counts + login. Never test restore on production. |

## 2. Performance / indexes

Current evidence (main `9adeabe`): pool `pool_size=10, max_overflow=10,
pool_recycle=1800, pool_timeout=30`, **`pool_pre_ping=True` (Zenn: keep ON,
never propose off)**, asyncpg `statement_cache_size=0` (PgBouncer pooler),
client-side `command_timeout` 60s default. Prod `DATABASE_URL` already on the
`-pooler` host (pooler switch closed). 60 index declarations in KPI models.

Rules:
- Remote cost model: statements × ~481ms RTT (proven 2026-11-27). Count
  statements, not local ms. N+1 on a remote DB is the #1 perf bug class here.
- Every FK used in a WHERE/JOIN gets an index; every hot list query gets a
  composite index matching its filter+sort. Partial unique indexes for
  one-current/one-active invariants (assignment B1, manual inputs).
- Cache purge correctness: audit READERS of cached groups, not just writers'
  purge table (proven 2026-11-07).
- Scheduler/seed code keeps its no-commit-while-holding-connection pattern.
- Index changes ship as migrations (lint rules in DATA.md); adding an index
  to a big table in production → `CREATE INDEX CONCURRENTLY` note for Core
  (cannot run inside Alembic transaction — needs `op.execute` + autocommit
  block, ALLOW-DATA style justification).

## 3. Hardening

- **Least-privilege DB account** (`kpi_app` split): Neon console steps done on
  TEST project 2026-10-24; app-side test awaiting Zenn; NOT live anywhere.
  Production must not run as DB owner.
- Secrets: DATABASE_URL only in platform env vars; never in repo (public),
  chat, memory, or docs. Rotate on any suspected exposure; TOTP key edited
  in place, never deleted.
- No manual SQL — schema via Alembic PR + Cyber PASS; data fixes via app
  code paths or a reviewed migration with ALLOW-DATA justification.
- Branch protection + required checks (`test`/`node-web`/`scan`); migration
  lint gate (DATA.md baseline) for new migrations.
- Pick DB by **branch name**, not project name (local DATABASE_URL points at
  TESTING branch literally named `production` — not a production DB).

## 4. Encrypted transfer

Current evidence: `DATABASE_SSL_REQUIRED=True` by default, **production
validator rejects disabling it**; engine passes asyncpg `ssl=True` for
non-localhost hosts. The URL validator strips `sslmode=`/`channel_binding=`
params (asyncpg rejects them) — TLS comes from connect_args, not the URL.

Rules:
- TLS always for any non-localhost DB connection; never set
  `DATABASE_SSL_REQUIRED=false` outside local dev.
- Connection strings travel only through platform secret stores — never
  chat/email/docs. Sharing a DATABASE_URL = sharing the database.
- File transfer (exports/backups): encrypted channel only; client PDF and
  Excel exports contain employee data — treat as confidential, Zenn sends
  to clients himself.

## Must / Should

| Pri | Action | Owner |
|---|---|---|
| MUST | PITR restore drill before Jan 2027 deploy | Core/Zenn (Neon console) + Database verify |
| MUST | MinIO production versioning enabled | Zenn |
| MUST | Snapshot-before-delete on every permanent delete | Whoever deletes |
| SHOULD | `kpi_app` least-privilege account live in production | Zenn console + Backend test |
| SHOULD | Quarterly index/statement-count review of hot paths | Database |
| SHOULD | Document restore runbook after first successful drill | Database |
