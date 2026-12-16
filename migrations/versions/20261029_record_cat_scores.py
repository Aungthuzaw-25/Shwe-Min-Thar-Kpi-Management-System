"""Store per-category score breakdowns on KPI records.

Revision ID: 20261029_record_cat_scores
Revises: 20261107_kpi_upload_jobs
"""

import sqlalchemy as sa
from alembic import op


revision = "20261029_record_cat_scores"
down_revision = "20261215_employment_effective_from"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("kpi_records", sa.Column("category_scores", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("kpi_records", "category_scores")
