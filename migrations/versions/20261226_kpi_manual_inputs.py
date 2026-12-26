"""Manual upload inputs storage (import preview field-level diff).

Revision ID: 20261226_kpi_manual_inputs
Revises: 20261219_assignment_one_per_period

New table ONLY. One append-only row per applied upload row
(employee+period): the parsed workbook values exactly as applied
(JSON {header: value}), source filename/job, uploader, applied_at.
The import preview reads the is_current row for field-level
old -> new diffs; a partial unique index guarantees at most one
current row per user+period.

NO backfill: records created before this table have no inputs row
and preview treats them as unknown-old -- old values are never
fabricated.

Retention mirrors KPI records: every FK SET NULL + name snapshots,
so user/period/record deletion and the 30-day upload-job prune
never erase input history.

Downgrade drops the table (input history goes with it).
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

revision = "20261226_kpi_manual_inputs"
down_revision = "20261219_assignment_one_per_period"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "kpi_manual_inputs",
        sa.Column("id", PG_UUID(as_uuid=True), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False,
                  server_default="false"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("user_id", PG_UUID(as_uuid=True), nullable=True),
        sa.Column("employee_name", sa.String(length=255), nullable=False),
        sa.Column("employee_email", sa.String(length=255), nullable=False),
        sa.Column("kpi_period_id", PG_UUID(as_uuid=True), nullable=True),
        sa.Column("period_label", sa.String(length=100), nullable=True),
        sa.Column("kpi_record_id", PG_UUID(as_uuid=True), nullable=True),
        sa.Column("upload_job_id", PG_UUID(as_uuid=True), nullable=True),
        sa.Column("source_filename", sa.String(length=255), nullable=True),
        sa.Column("uploaded_by_id", PG_UUID(as_uuid=True), nullable=True),
        sa.Column("uploaded_by_name", sa.String(length=255), nullable=True),
        sa.Column("values", sa.JSON(), nullable=False),
        sa.Column("values_hash", sa.String(length=64), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False,
                  server_default="true"),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["kpi_period_id"], ["kpi_periods.id"],
                                ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["kpi_record_id"], ["kpi_records.id"],
                                ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["upload_job_id"], ["kpi_upload_jobs.id"],
                                ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["uploaded_by_id"], ["users.id"],
                                ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_kpi_manual_inputs_user_id", "kpi_manual_inputs",
                    ["user_id"])
    op.create_index("ix_kpi_manual_inputs_employee_email",
                    "kpi_manual_inputs", ["employee_email"])
    op.create_index("ix_kpi_manual_inputs_kpi_period_id",
                    "kpi_manual_inputs", ["kpi_period_id"])
    op.create_index(
        "uq_kpi_manual_inputs_current",
        "kpi_manual_inputs",
        ["user_id", "kpi_period_id"],
        unique=True,
        postgresql_where=sa.text(
            "is_current = true AND user_id IS NOT NULL"
        ),
        sqlite_where=sa.text("is_current = 1 AND user_id IS NOT NULL"),
    )
    op.create_index("idx_kpi_manual_inputs_period_current",
                    "kpi_manual_inputs", ["kpi_period_id", "is_current"])
    op.create_index("idx_kpi_manual_inputs_job", "kpi_manual_inputs",
                    ["upload_job_id"])


def downgrade():
    op.drop_index("idx_kpi_manual_inputs_job",
                  table_name="kpi_manual_inputs")
    op.drop_index("idx_kpi_manual_inputs_period_current",
                  table_name="kpi_manual_inputs")
    op.drop_index("uq_kpi_manual_inputs_current",
                  table_name="kpi_manual_inputs")
    op.drop_index("ix_kpi_manual_inputs_kpi_period_id",
                  table_name="kpi_manual_inputs")
    op.drop_index("ix_kpi_manual_inputs_employee_email",
                  table_name="kpi_manual_inputs")
    op.drop_index("ix_kpi_manual_inputs_user_id",
                  table_name="kpi_manual_inputs")
    op.drop_table("kpi_manual_inputs")
