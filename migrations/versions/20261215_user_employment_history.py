"""User employment history (promotion / transfer / level change).

Revision ID: 20261215_user_employment_history
Revises: 20261107_kpi_upload_jobs

New table ONLY (no changes to existing tables). One append-only row
per department / position / level change, written by the user-update
flow in the same transaction as the change. The audit log keeps the
security trail; this table is the queryable reporting record.

Survival mirrors the departed-employee design: every FK is SET NULL
and every name is snapshotted, so hard-deleting the user, the
department or the position never erases the history. The CHECK keys
on the NAME snapshots + levels, never on the FK ids, so a later
SET NULL cannot violate it and block that delete.

Backfill: one "initial snapshot" seed row per existing non-deleted
user (old_* NULL, new_* = current department / position / level,
reason marks it as the launch seed). Users with no department,
position or level get no seed row -- there is nothing to record,
and the CHECK would reject an all-NULL row anyway. The first real
change after launch captures its own old -> new values, so history
is complete from launch onward; pre-launch changes are honestly
unknown (the old USER_UPDATED audit rows carry no old/new values).

Downgrade drops the table (seed rows go with it). Nothing else in
the schema references it, so the downgrade is exact.
"""

import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

revision = "20261215_user_employment_history"
down_revision = "20261107_kpi_upload_jobs"
branch_labels = None
depends_on = None

SEED_REASON = "Initial snapshot (employment-history feature launch)"


def upgrade():
    op.create_table(
        "user_employment_history",
        sa.Column("id", PG_UUID(as_uuid=True), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("user_id", PG_UUID(as_uuid=True), nullable=True),
        sa.Column("employee_name", sa.String(length=255), nullable=False),
        sa.Column("old_department_id", PG_UUID(as_uuid=True), nullable=True),
        sa.Column("old_department_name", sa.String(length=255), nullable=True),
        sa.Column("new_department_id", PG_UUID(as_uuid=True), nullable=True),
        sa.Column("new_department_name", sa.String(length=255), nullable=True),
        sa.Column("old_position_id", PG_UUID(as_uuid=True), nullable=True),
        sa.Column("old_position_name", sa.String(length=255), nullable=True),
        sa.Column("new_position_id", PG_UUID(as_uuid=True), nullable=True),
        sa.Column("new_position_name", sa.String(length=255), nullable=True),
        sa.Column("old_user_level", sa.String(length=2), nullable=True),
        sa.Column("new_user_level", sa.String(length=2), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("changed_by_id", PG_UUID(as_uuid=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["old_department_id"], ["departments.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["new_department_id"], ["departments.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["old_position_id"], ["positions.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["new_position_id"], ["positions.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["changed_by_id"], ["users.id"], ondelete="SET NULL"
        ),
        sa.CheckConstraint(
            "old_department_name IS NOT NULL"
            " OR new_department_name IS NOT NULL"
            " OR old_position_name IS NOT NULL"
            " OR new_position_name IS NOT NULL"
            " OR old_user_level IS NOT NULL"
            " OR new_user_level IS NOT NULL",
            name="ck_employment_history_has_change",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_user_employment_history_user_id",
        "user_employment_history",
        ["user_id"],
    )
    # Profile history view: one user, newest first.
    op.create_index(
        "idx_employment_history_user_created",
        "user_employment_history",
        ["user_id", "created_at"],
    )
    if op.get_context().as_sql:
        # Offline (--sql) render: the seed reads live rows, so it can
        # only run online (how the app runs migrations at startup).
        return
    _seed_initial_snapshots()


def _as_uuid(value):
    """Raw text SELECTs return UUIDs as objects on PostgreSQL but as
    strings on SQLite; normalize before inserting into UUID columns."""
    if value is None or isinstance(value, uuid.UUID):
        return value
    return uuid.UUID(str(value))


def _seed_initial_snapshots():
    """One seed row per existing non-deleted user with something to record.

    The membership picked is the first non-deleted one by created_at --
    the same row the engine and the user-update flow treat as THE
    membership (there is no is_primary column; multi-department
    membership is effectively unsupported today).
    """
    bind = op.get_bind()
    users = bind.execute(
        sa.text(
            "SELECT u.id, u.first_name, u.last_name,"
            " u.position_id, p.name AS position_name"
            " FROM users u"
            " LEFT JOIN positions p ON p.id = u.position_id"
            " WHERE u.is_deleted = false"
        )
    ).fetchall()
    if not users:
        return
    memberships = bind.execute(
        sa.text(
            "SELECT ud.user_id, ud.department_id, d.name AS department_name,"
            " ud.user_level"
            " FROM user_departments ud"
            " JOIN departments d ON d.id = ud.department_id"
            " WHERE ud.is_deleted = false"
            " ORDER BY ud.created_at"
        )
    ).fetchall()
    first_membership = {}
    for row in memberships:
        first_membership.setdefault(str(row.user_id), row)

    history = sa.table(
        "user_employment_history",
        sa.column("id", PG_UUID(as_uuid=True)),
        sa.column("is_deleted", sa.Boolean),
        sa.column("user_id", PG_UUID(as_uuid=True)),
        sa.column("employee_name", sa.String),
        sa.column("new_department_id", PG_UUID(as_uuid=True)),
        sa.column("new_department_name", sa.String),
        sa.column("new_position_id", PG_UUID(as_uuid=True)),
        sa.column("new_position_name", sa.String),
        sa.column("new_user_level", sa.String),
        sa.column("reason", sa.Text),
    )
    rows = []
    for user in users:
        membership = first_membership.get(str(user.id))
        department_id = membership.department_id if membership else None
        department_name = membership.department_name if membership else None
        user_level = membership.user_level if membership else None
        if not (department_name or user.position_name or user_level):
            continue
        rows.append(
            {
                "id": uuid.uuid4(),
                "is_deleted": False,
                "user_id": _as_uuid(user.id),
                "employee_name": f"{user.first_name} {user.last_name}".strip(),
                "new_department_id": _as_uuid(department_id),
                "new_department_name": department_name,
                "new_position_id": _as_uuid(user.position_id),
                "new_position_name": user.position_name,
                "new_user_level": user_level,
                "reason": SEED_REASON,
            }
        )
    if rows:
        bind.execute(history.insert(), rows)


def downgrade():
    op.drop_index(
        "idx_employment_history_user_created",
        table_name="user_employment_history",
    )
    op.drop_index(
        "ix_user_employment_history_user_id",
        table_name="user_employment_history",
    )
    op.drop_table("user_employment_history")
