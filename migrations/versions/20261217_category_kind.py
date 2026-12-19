"""Category kind tag (upload simplification Option A).

Revision ID: 20261217_category_kind
Revises: 20261029_record_cat_scores

Zenn approved Option A + legacy template (2026-12-17): the upload
template gets fixed columns (Attendance / Discipline / Target
Actual) mapped by category KIND, never by name, so uploaders never
need to know formula category names. Kinds:
ATTENDANCE | DISCIPLINE | TARGET | CUSTOM | TIMELINESS.

Two stores, one truth:
- ``kpi_formulas.categories`` JSON is authoritative (Backend reads
  ``KPICategoryConfig.kind`` from it). This migration backfills a
  ``kind`` key into every category dict that lacks a valid one.
- ``kpi_categories.kind`` column (new, CHECK-constrained, default
  CUSTOM) is the registry mirror for the builder picker, backfilled
  from the formula-derived name -> kind map, then by name heuristic.

Backfill heuristic (SA reviews/corrects in the builder afterwards):
evaluation_type TARGET -> TARGET; canonical timeliness name ->
TIMELINESS; attendance/absent/punctuality keywords (EN + Burmese)
-> ATTENDANCE; discipline/compliance/conduct keywords -> DISCIPLINE;
late keywords -> TIMELINESS; else CUSTOM. Attendance is checked
before late so "Attendance, Punctuality & Support" tags ATTENDANCE.

Backfill does NOT enforce one-category-per-kind: a formula with two
ATTENDANCE (or TARGET) categories gets both tagged; the builder /
Backend mapping decides (legacy template covers those formulas).

Downgrade strips ``kind`` from the JSON and drops the column --
SA-reviewed kinds are lost on downgrade (documented, accepted).
"""

import json
import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

revision = "20261217_category_kind"
down_revision = "20261217_merge_heads"
branch_labels = None
depends_on = None

KINDS = ("ATTENDANCE", "DISCIPLINE", "TARGET", "CUSTOM", "TIMELINESS")
TIMELINESS_NAME = "အချိန်မှီမတင်ပြခြင်း"
# When the same category name is tagged differently across formulas,
# the registry mirror keeps the most specific kind.
_KIND_PRIORITY = {"TARGET": 0, "ATTENDANCE": 1, "DISCIPLINE": 2,
                  "TIMELINESS": 3, "CUSTOM": 4}


def _kind_for(name, evaluation_type=None):
    normalized = str(name or "").strip().lower()
    if str(evaluation_type or "").strip().upper() == "TARGET":
        return "TARGET"
    if "အချိန်မှီ" in normalized:
        return "TIMELINESS"
    if any(k in normalized for k in (
        "attendance", "absent", "punctuality",
        "တက်ရောက်", "ပျက်ကွက်", "ရုံးတက်",
    )):
        return "ATTENDANCE"
    if any(k in normalized for k in (
        "discipline", "compliance", "conduct", "စည်းကမ်း", "လိုက်နာ",
    )):
        return "DISCIPLINE"
    if "နောက်ကျ" in normalized or "late" in normalized:
        return "TIMELINESS"
    return "CUSTOM"


def _as_uuid(value):
    """Raw SELECTs return UUIDs as objects on PostgreSQL, strings on
    SQLite; normalize before binding into a UUID column."""
    if value is None or isinstance(value, uuid.UUID):
        return value
    return uuid.UUID(str(value))


def _parse_categories(raw):
    """categories JSON may be a list or a JSON string; else None."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return None
    return raw if isinstance(raw, list) else None


def upgrade():
    # Batch mode: SQLite cannot ALTER ADD a CHECK constraint; on
    # PostgreSQL this emits the plain ALTERs.
    with op.batch_alter_table("kpi_categories") as batch:
        batch.add_column(
            sa.Column("kind", sa.String(length=20), nullable=False,
                      server_default="CUSTOM")
        )
        batch.create_check_constraint(
            "ck_kpi_categories_kind",
            "kind IN ('ATTENDANCE', 'DISCIPLINE', 'TARGET', 'CUSTOM', 'TIMELINESS')",
        )
    if op.get_context().as_sql:
        # Offline (--sql) render: backfill reads live rows, online only.
        return
    name_to_kind = _backfill_formula_json()
    _backfill_registry(name_to_kind)


def _backfill_formula_json():
    bind = op.get_bind()
    formulas = sa.table(
        "kpi_formulas",
        sa.column("id", PG_UUID(as_uuid=True)),
        sa.column("categories", sa.JSON),
    )
    name_to_kind = {}
    rows = bind.execute(
        sa.text("SELECT id, categories FROM kpi_formulas")
    ).fetchall()
    for row in rows:
        categories = _parse_categories(row.categories)
        if categories is None:
            continue
        changed = False
        for category in categories:
            if not isinstance(category, dict):
                continue
            kind = category.get("kind")
            if kind not in KINDS:
                kind = _kind_for(category.get("name"),
                                 category.get("evaluation_type"))
                category["kind"] = kind
                changed = True
            name = str(category.get("name") or "").strip()
            if name:
                current = name_to_kind.get(name)
                if current is None or (
                    _KIND_PRIORITY[kind] < _KIND_PRIORITY[current]
                ):
                    name_to_kind[name] = kind
        if changed:
            bind.execute(
                formulas.update()
                .where(formulas.c.id == _as_uuid(row.id))
                .values(categories=categories)
            )
    return name_to_kind


def _backfill_registry(name_to_kind):
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, name FROM kpi_categories")
    ).fetchall()
    for row in rows:
        kind = name_to_kind.get(str(row.name or "").strip())
        if kind is None:
            kind = _kind_for(row.name)
        if kind != "CUSTOM":
            bind.execute(
                sa.text(
                    "UPDATE kpi_categories SET kind = :kind WHERE id = :id"
                ),
                {"kind": kind, "id": row.id},
            )


def downgrade():
    if not op.get_context().as_sql:
        bind = op.get_bind()
        formulas = sa.table(
            "kpi_formulas",
            sa.column("id", PG_UUID(as_uuid=True)),
            sa.column("categories", sa.JSON),
        )
        rows = bind.execute(
            sa.text("SELECT id, categories FROM kpi_formulas")
        ).fetchall()
        for row in rows:
            categories = _parse_categories(row.categories)
            if categories is None:
                continue
            changed = False
            for category in categories:
                if isinstance(category, dict) and "kind" in category:
                    del category["kind"]
                    changed = True
            if changed:
                bind.execute(
                    formulas.update()
                    .where(formulas.c.id == _as_uuid(row.id))
                    .values(categories=categories)
                )
    with op.batch_alter_table("kpi_categories") as batch:
        batch.drop_constraint("ck_kpi_categories_kind", type_="check")
        batch.drop_column("kind")
