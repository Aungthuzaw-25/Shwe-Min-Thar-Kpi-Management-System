import enum

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID

from app.database.base import BaseModel


class WhatsNewVisibility(str, enum.Enum):
    """Audience family for a what's-new entry (relevance filter,
    NOT a security boundary — entries contain no sensitive info)."""

    ALL = "ALL"
    SUPER_ADMIN = "SUPER_ADMIN"
    ADMIN = "ADMIN"
    EMPLOYEE = "EMPLOYEE"


class WhatsNewStatus(str, enum.Enum):
    DRAFT = "DRAFT"
    PUBLISHED = "PUBLISHED"


class WhatsNewEntry(BaseModel):
    """A what's-new announcement (Burmese-only for launch).

    Stored as String columns + Python str-Enums (no PG enum type
    to manage). Soft-delete via BaseModel.is_deleted.
    """

    __tablename__ = "whats_new_entries"

    title = Column(String(200), nullable=False)
    body = Column(Text, nullable=False)
    how_to = Column(Text, nullable=True)
    link_path = Column(String(255), nullable=True)
    link_label = Column(String(100), nullable=True)
    image_path = Column(String(255), nullable=True)
    visible_to = Column(
        String(20), nullable=False, default="ALL", index=True
    )
    status = Column(String(20), nullable=False, default="DRAFT", index=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    created_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )


class LogLevel(enum.Enum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"

class SystemSetting(BaseModel):
    """Global configuration for the KPI system"""
    __tablename__ = "system_settings"

    key = Column(String(100), unique=True, nullable=False, index=True)
    value = Column(JSON, nullable=False)
    description = Column(Text, nullable=True)

class SystemEventLog(BaseModel):
    """System-level background jobs and event logging"""
    __tablename__ = "system_event_logs"

    event_type = Column(String(100), nullable=False, index=True) # e.g., "MONTHLY_ROLLUP", "EMAIL_SYNC"
    level = Column(Enum(LogLevel), default=LogLevel.INFO, nullable=False)
    message = Column(Text, nullable=False)
    details = Column(JSON, nullable=True)

class SystemHealthSnapshot(BaseModel):
    """One recorded System Health check (history/graphs).

    Written by the health checker/scheduler with REAL check results
    only -- never seeded or backfilled (no fake history; graphs are
    empty until real checks accumulate). ``components`` is the
    health payload's per-component dict exactly as checked
    ({name: {status, message, details, latency_ms}}).

    Retention: writer prunes rows older than 8 days (graphs show
    the last 7 days + buffer), same prune pattern as upload jobs.
    """

    __tablename__ = "system_health_snapshots"

    __table_args__ = (
        # Graph range reads + 8-day prune scan.
        Index("idx_health_snapshots_checked_at", "checked_at"),
        # Status-filtered history (e.g. FAIL episodes).
        Index("idx_health_snapshots_overall_checked",
              "overall_status", "checked_at"),
        CheckConstraint(
            "overall_status IN ('OK', 'WARNING', 'FAIL')",
            name="ck_health_snapshots_overall_status",
        ),
    )

    checked_at = Column(DateTime(timezone=True), nullable=False,
                        server_default=func.now())
    overall_status = Column(String(20), nullable=False)
    components = Column(JSON, nullable=False)
    duration_ms = Column(Integer, nullable=True)
