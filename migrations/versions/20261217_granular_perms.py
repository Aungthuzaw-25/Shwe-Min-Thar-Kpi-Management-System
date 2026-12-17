"""Granular permissions Stage 1+2: split kpi.create/kpi.edit into
child codes granted to exactly the parents' current holders, and
close the B3 override unique NULL hole with partial unique indexes.

Revision ID: 20261217_granular_perms
Revises: 20261215_employment_effective_from
"""
from alembic import op
import sqlalchemy as sa

revision = "20261217_granular_perms"
down_revision = "20261029_record_cat_scores"
branch_labels = None
depends_on = None

CHILDREN = [
    ("kpi.formula.create", "Create KPI formulas", "kpi.create"),
    ("kpi.period.create", "Create KPI periods", "kpi.create"),
    ("kpi.action_plan.create", "Create action plans", "kpi.create"),
    ("kpi.upload", "Upload KPI workbook", "kpi.create"),
    ("kpi.formula.edit", "Edit KPI formulas", "kpi.edit"),
    ("kpi.period.edit", "Edit KPI periods", "kpi.edit"),
    ("kpi.target.edit", "Edit KPI targets", "kpi.edit"),
    ("kpi.action_plan.edit", "Edit action plans", "kpi.edit"),
]


def upgrade() -> None:
    conn = op.get_bind()
    for code, description, parent in CHILDREN:
        conn.execute(
            sa.text(
                """
                INSERT INTO permissions (id, code, description, is_deleted, created_at)
                VALUES (gen_random_uuid(), :code, :description, false, now())
                ON CONFLICT (code) DO NOTHING
                """
            ),
            {"code": code, "description": description},
        )
        # Grant the child to exactly the roles holding the parent —
        # effective access is unchanged.
        conn.execute(
            sa.text(
                """
                INSERT INTO role_permissions (id, role_id, permission_id, is_deleted, created_at)
                SELECT gen_random_uuid(), rp.role_id, child.id, false, now()
                FROM role_permissions rp
                JOIN permissions parent ON parent.id = rp.permission_id
                JOIN permissions child ON child.code = :code
                WHERE parent.code = :parent
                ON CONFLICT (role_id, permission_id) DO NOTHING
                """
            ),
            {"code": code, "parent": parent},
        )

    # B3: one override per (user, permission, scope, department);
    # NULL department previously bypassed the unique constraint.
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_override_user_perm_scope_nodept
        ON user_permission_overrides (user_id, permission_id, scope)
        WHERE department_id IS NULL
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_override_user_perm_scope_dept
        ON user_permission_overrides (user_id, permission_id, scope, department_id)
        WHERE department_id IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_override_user_perm_scope_dept")
    op.execute("DROP INDEX IF EXISTS uq_override_user_perm_scope_nodept")
    conn = op.get_bind()
    for code, _description, _parent in CHILDREN:
        conn.execute(
            sa.text(
                """
                DELETE FROM role_permissions
                WHERE permission_id IN (SELECT id FROM permissions WHERE code = :code)
                """
            ),
            {"code": code},
        )
        conn.execute(
            sa.text("DELETE FROM permissions WHERE code = :code"), {"code": code}
        )
