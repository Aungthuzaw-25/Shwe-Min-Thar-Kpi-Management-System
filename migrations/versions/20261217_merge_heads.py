"""Merge the two 2026-12-17 heads back into one.

PRs #161 (granular perms) and #162 (task category tag) both chained
onto 20261029_record_cat_scores and both merged, leaving two heads.
This empty merge revision joins them; already-applied databases on
either branch upgrade cleanly.

Revision ID: 20261217_merge_heads
Revises: 20261217_granular_perms, 20261217_task_category_tag
"""

revision = "20261217_merge_heads"
down_revision = ("20261217_granular_perms", "20261217_task_category_tag")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
