from sqlalchemy import CheckConstraint, Column, Date, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.database.base import BaseModel


class UserEmploymentHistory(BaseModel):
    """One promotion / transfer / level change for one employee.

    Append-only. Written by the user-update flow in the SAME
    transaction as the change itself (department membership +
    position + level), so history can never disagree with the live
    rows. The audit log keeps the security trail (who changed what,
    old -> new JSON); this table exists because audit JSON is not
    queryable for reporting ("who was in department X", "promotion
    history on the profile").

    Survival rules mirror the departed-employee design: every FK is
    SET NULL and every name is snapshotted, so hard-deleting the
    user, the department or the position never erases the history.
    ``employee_name`` is the name at change time.

    The CHECK keys on the NAME snapshots + levels, never on the FK
    ids: a later SET NULL (department/position/user deleted) must
    not be able to violate it and block that delete.

    A row with all ``old_*`` NULL is the launch seed ("initial
    snapshot") written by the migration for existing users.

    KPI timing rule (Zenn, 2026-12-15): a mid-period promotion or
    transfer must NOT change the current period's KPI. Formula
    resolution therefore reads employment AS OF the period start
    from this table: the latest row whose effective date is on or
    before the period's start date (Yangon) supplies the
    department / position / level. ``effective_from`` is that
    effective date when HR records the change late (or early);
    NULL means the Yangon date of ``created_at``.
    """

    __tablename__ = "user_employment_history"

    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    employee_name = Column(String(255), nullable=False)

    old_department_id = Column(
        UUID(as_uuid=True),
        ForeignKey("departments.id", ondelete="SET NULL"),
        nullable=True,
    )
    old_department_name = Column(String(255), nullable=True)
    new_department_id = Column(
        UUID(as_uuid=True),
        ForeignKey("departments.id", ondelete="SET NULL"),
        nullable=True,
    )
    new_department_name = Column(String(255), nullable=True)

    old_position_id = Column(
        UUID(as_uuid=True),
        ForeignKey("positions.id", ondelete="SET NULL"),
        nullable=True,
    )
    old_position_name = Column(String(255), nullable=True)
    new_position_id = Column(
        UUID(as_uuid=True),
        ForeignKey("positions.id", ondelete="SET NULL"),
        nullable=True,
    )
    new_position_name = Column(String(255), nullable=True)

    old_user_level = Column(String(2), nullable=True)  # L0 / L1 / L2
    new_user_level = Column(String(2), nullable=True)

    reason = Column(Text, nullable=True)
    # Effective date of the change (Yangon date) for KPI period
    # resolution; NULL = Yangon date of created_at. See class docstring.
    effective_from = Column(Date, nullable=True)
    changed_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    __table_args__ = (
        # Profile history view: one user, newest first.
        Index(
            "idx_employment_history_user_created",
            "user_id",
            "created_at",
        ),
        CheckConstraint(
            "old_department_name IS NOT NULL"
            " OR new_department_name IS NOT NULL"
            " OR old_position_name IS NOT NULL"
            " OR new_position_name IS NOT NULL"
            " OR old_user_level IS NOT NULL"
            " OR new_user_level IS NOT NULL",
            name="ck_employment_history_has_change",
        ),
    )

    user = relationship("User", foreign_keys=[user_id])
    changed_by = relationship("User", foreign_keys=[changed_by_id])
