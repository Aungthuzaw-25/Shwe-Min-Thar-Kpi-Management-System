"""Task category tag Stage 1+2: tasks.formula_id +
task_reviews.deduction_rule_id, category_id backfill by name.

Revision ID: 20261217_task_category_tag
Revises: 20261215_employment_effective_from
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261217_task_category_tag"
down_revision = "20261029_record_cat_scores"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column("formula_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_tasks_formula_id", "tasks", "kpi_formulas",
        ["formula_id"], ["id"], ondelete="SET NULL",
    )
    op.create_index("ix_tasks_formula_id", "tasks", ["formula_id"])

    op.add_column(
        "task_reviews",
        sa.Column("deduction_rule_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_task_reviews_deduction_rule_id", "task_reviews",
        "kpi_scoring_rule_items", ["deduction_rule_id"], ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_task_reviews_deduction_rule_id", "task_reviews", ["deduction_rule_id"]
    )

    # Backfill category_id by exact name where safe (kpi_categories.name
    # is unique). formula_id stays NULL for legacy rows: the category
    # name alone cannot prove which formula it came from.
    op.execute(
        """
        UPDATE tasks t
        SET category_id = c.id
        FROM kpi_categories c
        WHERE t.category_id IS NULL AND t.category = c.name
        """
    )


def downgrade() -> None:
    op.drop_index("ix_task_reviews_deduction_rule_id", table_name="task_reviews")
    op.drop_constraint(
        "fk_task_reviews_deduction_rule_id", "task_reviews", type_="foreignkey"
    )
    op.drop_column("task_reviews", "deduction_rule_id")
    op.drop_index("ix_tasks_formula_id", table_name="tasks")
    op.drop_constraint("fk_tasks_formula_id", "tasks", type_="foreignkey")
    op.drop_column("tasks", "formula_id")
