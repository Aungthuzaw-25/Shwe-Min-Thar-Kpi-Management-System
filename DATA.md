# DATA.md — KPI data correctness rules (Alembic + PostgreSQL)

Owner: Database Agent. Applies to every schema/data change in the KPI repo.
Companion: `scripts/migration_safety_lint.py` — static checks, no DB needed.
CI gate: `test` job runs the lint over all migrations and diffs findings
against `scripts/migration_safety_baseline.txt`; a NEW MUST finding fails CI,
a new SHOULD finding warns. Historical baseline findings never fail.

## Standing rules (Zenn + project decisions)

| # | Rule |
|---|---|
| 1 | **No manual SQL** on any platform/database. All changes via Alembic migration in a PR. |
| 2 | **Backup before every permanent delete** — Neon branch snapshot `backup-YYYYMMDD-HHMM-<what>` (runbook: `pre-delete-backup-runbook.md`). Neon PITR is the primary safety layer. |
| 3 | **KPI history survives user deletion** — records/tasks/audit/inputs: FK `SET NULL` + name/email/label snapshots, never CASCADE into history. Hard delete only after year end + full-year report + backup. |
| 4 | **Never fabricate old values** — no backfill inventing data (e.g. manual inputs: pre-existing records = unknown-old). Backfill only from a real source, stated in the migration docstring. |
| 5 | **Fail loudly, never silently delete** — constraint migrations pre-check duplicates and raise with count + fix instruction (B1 pattern). |
| 6 | **Single Alembic head** — verify before PR; second merger re-chains (one line) or adds a merge revision. Missing-migration-file incident (2026-12-21): before telling Zenn to pull/rebuild, verify needed migrations are ON main. |
| 7 | **Security first** — no PR without Cyber PASS; `pool_pre_ping` stays ON. |

## Migration authoring rules (lint-enforced)

**MUST** (lint blocks): real `downgrade()` (merge revisions exempt) · revision id unique, ≤255 chars · single head · no `NOT NULL` add_column without `server_default` · no `drop_table`/`drop_column` in upgrade without `ALLOW-DROP` comment + backup note · no raw DELETE/UPDATE/TRUNCATE/DROP SQL without `ALLOW-DATA` comment stating source + reversibility.

**SHOULD** (fix or justify in PR): unique index on existing table gets a duplicate pre-check (fail-loudly guard) · every FK states `ondelete` explicitly · revision id `YYYYMMDD_snake_case` · partial index declares BOTH `postgresql_where` and `sqlite_where` (tests run SQLite — PG-only where silently becomes full-unique there).

**Patterns:** expand → backfill → contract for risky changes (add nullable → backfill from real source → set NOT NULL in a later migration) · `server_default` for booleans as `"true"`/`"false"` strings (PG+SQLite) · snapshot columns beside every history FK · proof script on scratch SQLite (exact counts) + PG DDL offline render before handoff · isolated pytest basetemp.

## Lint validation run (2026-12-27, main `9adeabe`, 44 migrations)

Head from lint = `20261226_kpi_manual_inputs` — matches Alembic ✅.
**10 MUST + 8 SHOULD findings, ALL in already-applied historical migrations**
(Sep–Dec 2026: smtp-password removal, secure-auth drop_column, lockout/retention/
category backfill UPDATEs, 3 empty downgrades, idempotency FK without ondelete,
2 PG-only partial indexes, 2 unique indexes without pre-check).

**Do NOT edit applied migrations to silence these** — applied files are history;
editing them does not re-run anywhere and only creates drift. The lint gates
**new** migrations: CI runs the full lint and diffs against the committed
baseline (`scripts/migration_safety_baseline.txt`, the 18 findings above,
compared as a multiset so an extra copy of a baselined finding still counts).
Any NEW MUST finding fails CI; a new SHOULD finding warns and needs
justification in the PR. Regenerating the baseline is a reviewed change,
never a way to silence a new finding.

## Must / Should actions

| Pri | Action | Owner |
|---|---|---|
| MUST | ~~Add lint to QA/CI gate for changed migration files (baseline above)~~ DONE 2026-12-27: lint + baseline in `scripts/`, gate step in CI `test` job | DevOps |
| MUST | Every new migration: proof script + single-head verify in handoff | Database (standing) |
| SHOULD | Idempotency FK `ondelete=CASCADE` fix (audit H2) in next cleanup migration | Database, when dispatched |
| SHOULD | Add `sqlite_where` twins for the 2 PG-only partial indexes via new migration (drop+recreate index) — test fidelity | Database, cleanup batch |
| SHOULD | ~~Move lint into repo `scripts/` so CI can run it~~ DONE 2026-12-27 (with DATA.md at repo root) | DevOps |
