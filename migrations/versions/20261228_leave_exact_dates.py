"""Leave exact dates column (non-contiguous leave days).

Revision ID: 20261228_leave_exact_dates
Revises: 20261226_kpi_manual_inputs

Adds users.leave_dates: JSON list of ISO date strings
(["2026-12-03", "2026-12-05"]) for exact leave days, mirroring
Off Day exact dates. Nullable, NO backfill: existing range-only
leave (leave_start_date/leave_end_date) keeps NULL and Backend
writes exact dates on the next set-leave -- old dates are never
fabricated from a range (weekends/holidays inside a range are
unknowable after the fact).

Downgrade drops the column (exact-date lists go with it; the
range columns remain).
"""

import sqlalchemy as sa
from alembic import op

revision = "20261228_leave_exact_dates"
down_revision = "20261226_kpi_manual_inputs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("leave_dates", sa.JSON(),
                                     nullable=True))


def downgrade():
    op.drop_column("users", "leave_dates")
