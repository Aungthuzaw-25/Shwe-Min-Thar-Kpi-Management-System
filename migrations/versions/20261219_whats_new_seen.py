"""Per-user What's New seen markers (NEW badge clears on view).

Revision ID: 20261219_whats_new_seen
Revises: 20261217_category_kind
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261219_whats_new_seen"
down_revision = "20261217_category_kind"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "whats_new_seen",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("whats_new_entries.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "user_id", "entry_id", name="uq_whats_new_seen_user_entry"
        ),
    )
    op.create_index("ix_whats_new_seen_user_id", "whats_new_seen", ["user_id"])
    op.create_index("ix_whats_new_seen_entry_id", "whats_new_seen", ["entry_id"])


def downgrade() -> None:
    op.drop_table("whats_new_seen")
