"""System health snapshots (history/graphs, real checks only).

Revision ID: 20261228_health_snapshots
Revises: 20261228_leave_exact_dates

New table ONLY, NO seed/backfill -- graphs stay empty until real
health checks are recorded (no fake history). One row per check:
checked_at, overall_status (OK/WARNING/FAIL, CHECK), components
JSON exactly as checked, duration_ms. Indexed for graph range
reads, status-filtered history, and the writer's 8-day prune.

Downgrade drops the table.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

revision = "20261228_health_snapshots"
down_revision = "20261228_leave_exact_dates"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "system_health_snapshots",
        sa.Column("id", PG_UUID(as_uuid=True), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False,
                  server_default="false"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
        sa.Column("overall_status", sa.String(length=20),
                  nullable=False),
        sa.Column("components", sa.JSON(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "overall_status IN ('OK', 'WARNING', 'FAIL')",
            name="ck_health_snapshots_overall_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_health_snapshots_checked_at",
                    "system_health_snapshots", ["checked_at"])
    op.create_index("idx_health_snapshots_overall_checked",
                    "system_health_snapshots",
                    ["overall_status", "checked_at"])


def downgrade():
    op.drop_index("idx_health_snapshots_overall_checked",
                  table_name="system_health_snapshots")
    op.drop_index("idx_health_snapshots_checked_at",
                  table_name="system_health_snapshots")
    op.drop_table("system_health_snapshots")
