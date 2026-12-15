"""Employment-history effective date (KPI timing rule).

Revision ID: 20261215_employment_effective_from
Revises: 20261215_user_employment_history

Zenn's rule (2026-12-15): a promotion/transfer mid-period must NOT
change the current period's KPI -- November promoted on Nov 15 still
calculates with the old formula; the new position's formula applies
from the next period. Formula resolution therefore reads employment
AS OF the period start from user_employment_history.

One column ONLY: ``effective_from`` (Date, nullable) -- the date the
change takes effect for KPI resolution, for when HR records a change
late (or early). NULL means the Yangon date of ``created_at``, so no
backfill is needed: seed rows and rows written before this column
existed resolve by their created_at date.

No new index: history rows per user are few (changes are rare); the
resolver fetches a user's rows via the existing (user_id, created_at)
index and picks by effective date in Python. The bulk (upload /
template) path fetches all scoped users' rows in ONE query.

Downgrade drops the column. Nothing else references it.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261215_employment_effective_from"
down_revision = "20261215_user_employment_history"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "user_employment_history",
        sa.Column("effective_from", sa.Date(), nullable=True),
    )


def downgrade():
    op.drop_column("user_employment_history", "effective_from")
