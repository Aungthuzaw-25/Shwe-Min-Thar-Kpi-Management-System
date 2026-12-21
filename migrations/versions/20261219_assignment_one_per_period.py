"""One active KPI assignment per user+period (consistency audit B1).

Revision ID: 20261219_assignment_one_per_period
Revises: 20261217_category_kind

The engine hard-raises ValueError when two assignments with
DIFFERENT formulas exist for one user+period, but the only unique
constraint was (user_id, kpi_formula_id, kpi_period_id) -- so a
second assignment was accepted at write time and then poisoned
every later calculation/upload/template resolution for that
employee+period until manually cleaned.

Partial unique index: one ACTIVE assignment per (user, period).
Soft-deleted rows stay exempt (restore-on-reuse keeps working) and
departed rows (user_id NULL after SET NULL) stay exempt.

If duplicate active assignments already exist, the migration FAILS
LOUDLY with the offending count instead of silently deleting data:
clean them up (soft-delete the wrong assignment) and re-run.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261219_assignment_one_per_period"
down_revision = "20261219_whats_new_seen"
branch_labels = None
depends_on = None

INDEX_NAME = "uq_kpi_assignment_one_per_user_period"


def upgrade():
    if not op.get_context().as_sql:
        bind = op.get_bind()
        duplicates = bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM ("
                " SELECT user_id, kpi_period_id FROM kpi_assignments"
                " WHERE is_deleted = false AND user_id IS NOT NULL"
                " GROUP BY user_id, kpi_period_id HAVING COUNT(*) > 1"
                ") AS dup"
            )
        ).scalar()
        if duplicates:
            raise RuntimeError(
                f"Cannot add {INDEX_NAME}: {duplicates} user+period "
                "pair(s) already have multiple active KPI assignments. "
                "Soft-delete the wrong assignment for each pair, then "
                "re-run the migration. No data was changed."
            )
    op.create_index(
        INDEX_NAME,
        "kpi_assignments",
        ["user_id", "kpi_period_id"],
        unique=True,
        postgresql_where=sa.text(
            "is_deleted = false AND user_id IS NOT NULL"
        ),
        sqlite_where=sa.text("is_deleted = 0 AND user_id IS NOT NULL"),
    )


def downgrade():
    op.drop_index(INDEX_NAME, table_name="kpi_assignments")
