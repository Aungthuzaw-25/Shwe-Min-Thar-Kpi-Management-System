"""
Enterprise KPI Domain Models (Single Source of Truth)
Enhanced with High-Performance Indexing & Referential Integrity
"""
import enum
from uuid import uuid4

from sqlalchemy import (
    text,
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database.base import BaseModel

DEPARTMENTS_ID = "departments.id"
POSITIONS_ID = "positions.id"
KPI_FORMULAS_ID = "kpi_formulas.id"
USERS_ID = "users.id"
SET_NULL = "SET NULL"
ALL_DELETE_ORPHAN = "all, delete-orphan"

# =============================================================================
# 🌟 1. ENUMS (String-backed Enums for Zero-Serialization Bugs)
# =============================================================================
class FormulaScope(str, enum.Enum):
    """Formula အကျုံးဝင်မည့် နယ်ပယ် သတ်မှတ်ချက်"""
    COMPANY = "COMPANY"           # ကုမ္ပဏီတစ်ခုလုံးအတွက် အများသုံး
    DEPARTMENT = "DEPARTMENT"     # ဌာနအလိုက် သီးသန့်
    ROLE_LEVEL = "ROLE_LEVEL"     # ရာထူး (L0, L1, L2) အလိုက် သီးသန့်

class FormulaStatus(str, enum.Enum):
    """Formula Lifecycle Workflow Statuses"""
    DRAFT = "DRAFT"
    REVIEW = "REVIEW"
    APPROVED = "APPROVED"
    ACTIVE = "ACTIVE"
    ARCHIVED = "ARCHIVED"

class PeriodType(str, enum.Enum):
    """KPI Evaluation Frequency"""
    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"
    QUARTERLY = "QUARTERLY"
    YEARLY = "YEARLY"

class KPIStatus(str, enum.Enum):
    """Enterprise ၅-ဆင့် သတ်မှတ်ချက် (EXCELLENT မှ POOR အထိ)"""
    EXCELLENT = "EXCELLENT"  # 90-100%
    VERY_GOOD = "VERY_GOOD"  # 80-89%
    GOOD = "GOOD"            # 60-79%
    FAIR = "FAIR"            # 40-59%
    POOR = "POOR"            # 0-39%

class KPIPeriodStatus(str, enum.Enum):
    """Lifecycle statuses for KPI Evaluation Cycles"""
    DRAFT = "DRAFT"
    OPEN = "OPEN"
    IN_PROGRESS = "IN_PROGRESS"
    REVIEW = "REVIEW"
    FINALIZED = "FINALIZED"
    LOCKED = "LOCKED"
    CANCELLED = "CANCELLED"

class ActionPlanStatus(str, enum.Enum):
    """Performance Improvement Plan (PIP) Lifecycle"""
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    COMPLETED = "COMPLETED"

# =============================================================================
# 🌟 2. DATA MODELS
# =============================================================================

class KPILevelSetting(BaseModel):
    """L0, L1, L2 များအတွက် KPI တွက်/မတွက် အဖွင့်အပိတ်လုပ်ရန်"""
    __tablename__ = "kpi_level_settings"

    department_id = Column(UUID(as_uuid=True), ForeignKey(DEPARTMENTS_ID, ondelete="CASCADE"), nullable=True, index=True)
    level_name = Column(String(10), nullable=False)  # 'L0', 'L1', 'L2'
    is_enabled = Column(Boolean, default=False, nullable=False)

    # Relationships
    department = relationship("Department")

    __table_args__ = (
        Index('idx_level_setting_lookup', 'department_id', 'level_name'),
    )


class KPIFormula(BaseModel):
    """Task 5.1: Configurable Enterprise KPI Formulas"""
    __tablename__ = "kpi_formulas"

    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    expression = Column(Text, nullable=True)

    # Targeting & Organizational Mapping
    region_town = Column(String(100), nullable=True, index=True)
    department_id = Column(UUID(as_uuid=True), ForeignKey(DEPARTMENTS_ID, ondelete="CASCADE"), nullable=False, index=True)
    position_name = Column(String(100), nullable=True)
    position_id = Column(UUID(as_uuid=True), ForeignKey(POSITIONS_ID, ondelete=SET_NULL), nullable=True, index=True)
    user_level = Column(String(10), nullable=False, index=True)  # 'L0', 'L1', 'L2'

    # Categories, Weights & Rules Payload
    categories = Column(JSON, nullable=False)
    scope = Column(SQLEnum(FormulaScope), default=FormulaScope.DEPARTMENT, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False, index=True)

    # Workflow & Versioning
    version = Column(Integer, default=1, nullable=False)
    status = Column(SQLEnum(FormulaStatus), default=FormulaStatus.DRAFT, nullable=False, index=True)
    parent_formula_id = Column(UUID(as_uuid=True), ForeignKey(KPI_FORMULAS_ID, ondelete=SET_NULL), nullable=True)

    effective_month = Column(String(7), nullable=True, index=True) # "YYYY-MM"
    # Lifecycle: NULL = open. Set when the formula auto-closes (its
    # linked periods have all ended) or is closed manually. A closed
    # formula never applies and is never deleted — its rules stay for
    # later reuse; reviving clears this stamp and requires NEW period
    # links (old links stay non-current history).
    closed_at = Column(DateTime(timezone=True), nullable=True)
    created_by_id = Column(UUID(as_uuid=True), ForeignKey(USERS_ID, ondelete=SET_NULL), nullable=True)

    # Relationships
    department = relationship("Department")
    position = relationship("Position")
    creator = relationship("User", foreign_keys=[created_by_id])
    scoring_rules = relationship("KPIScoringRuleItem", back_populates="formula", cascade=ALL_DELETE_ORPHAN, lazy="selectin")
    parent_formula = relationship("KPIFormula", remote_side=lambda: [KPIFormula.id], foreign_keys=[parent_formula_id])

    __table_args__ = (
        Index('idx_formula_targeting', 'department_id', 'user_level', 'status', 'is_active'),
    )


class KPIFormulaPeriod(BaseModel):
    """Explicit link: a formula applies to a specific KPI period.

    Read rule (back-compat): only CURRENT links count. A formula
    with current links applies to exactly those periods; a formula
    with NO link rows at all keeps the legacy ``effective_month``
    rule unchanged. A formula whose links all became non-current
    (closed, or periods unlinked) applies NOWHERE until new links
    are added — it never falls back to the legacy rule, because it
    was explicitly linked once. Link rows are kept as history when
    they stop being current (``is_current`` flips to false); they
    are hard-removed only when either side is deleted (CASCADE on
    both FKs).
    """

    __tablename__ = "kpi_formula_periods"

    formula_id = Column(
        UUID(as_uuid=True), ForeignKey(KPI_FORMULAS_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    period_id = Column(
        UUID(as_uuid=True), ForeignKey("kpi_periods.id", ondelete="CASCADE"), nullable=False, index=True
    )
    is_current = Column(Boolean, nullable=False, default=True)

    __table_args__ = (
        UniqueConstraint("formula_id", "period_id", name="uq_formula_period_link"),
    )


class KPIPeriod(BaseModel):
    """Task 3.3: KPI Period Lifecycle Management"""
    __tablename__ = "kpi_periods"

    label = Column(String(100), nullable=False, index=True) # e.g., "November 2026", "Q3 2026"
    start_date = Column(DateTime(timezone=True), nullable=False, index=True)
    end_date = Column(DateTime(timezone=True), nullable=False, index=True)
    status = Column(SQLEnum(KPIPeriodStatus), default=KPIPeriodStatus.DRAFT, nullable=False, index=True)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)

    # Relationships
    records = relationship("KPIRecord", back_populates="period", cascade=ALL_DELETE_ORPHAN)


class KPIRecord(BaseModel):
    """Task 5.2 - 5.6: KPI Evaluation Aggregated Records"""
    __tablename__ = "kpi_records"

    user_id = Column(UUID(as_uuid=True), ForeignKey(USERS_ID, ondelete=SET_NULL), nullable=True, index=True)
    department_id = Column(UUID(as_uuid=True), ForeignKey(DEPARTMENTS_ID, ondelete=SET_NULL), nullable=True, index=True)
    formula_id = Column(UUID(as_uuid=True), ForeignKey(KPI_FORMULAS_ID, ondelete=SET_NULL), nullable=True, index=True)
    kpi_period_id = Column(UUID(as_uuid=True), ForeignKey("kpi_periods.id", ondelete=SET_NULL), nullable=True, index=True)

    # Identity snapshot taken when the record is calculated, so a past
    # score stays attributable even after the account is archived/removed.
    employee_name = Column(String(255), nullable=True)
    department_name = Column(String(255), nullable=True)
    # Stamped by the offboarding flow (a record is calculated before the
    # person leaves, so this cannot be filled at calculation time) —
    # powers the "Resigned · <date>" badge on history views after the
    # account row itself is gone.
    employee_resigned_at = Column(Date, nullable=True)
    # Grouping key to the departed-identity registry row, set by the
    # hard-delete flow. Exact per-person grouping/relink must use this
    # id, never the name/email snapshots (names repeat; emails can be
    # re-registered by someone else later).
    departed_identity_id = Column(
        UUID(as_uuid=True),
        ForeignKey("departed_identities.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    period_type = Column(SQLEnum(PeriodType), nullable=False, index=True)
    period_start = Column(DateTime(timezone=True), nullable=False, index=True)
    period_end = Column(DateTime(timezone=True), nullable=False)

    # Enterprise Scoring (Out of 5.0 Base & Percentage)
    raw_score = Column(Float, nullable=False, default=0.0)
    weighted_score = Column(Float, nullable=False, default=0.0)
    percentage = Column(Float, nullable=False, default=0.0)

    status_bucket = Column(SQLEnum(KPIStatus), nullable=False, default=KPIStatus.GOOD, index=True)

    # Per-TARGET-category over-achievement at calculation time
    # (list of {category, direction, target_value, actual_value,
    # exceeded, exceeded_pct, actual_zero?}). Scores are capped, so
    # this is the only place the excess survives — it powers the
    # over-achievement notice and the Frontend badge. NULL = record
    # predates the feature or has no TARGET categories.
    exceeded_categories = Column(JSON, nullable=True)

    # Per-category breakdown of the engine total, written at
    # calculation time (see score_formula_categories_detailed).
    # NULL = record predates the feature. One entry per formula
    # category: {category, score, max_score, weight}; score is the
    # engine's raw category score (0..max_score, before weighting)
    # and weight the fraction applied in the total, so
    # sum(score * weight) == weighted_score for a stored breakdown.
    category_scores = Column(JSON, nullable=True)

    # Admin Overrides & Freezing
    is_frozen = Column(Boolean, default=False, index=True)
    is_overridden = Column(Boolean, default=False)
    override_reason = Column(Text, nullable=True)

    # Relationships
    user = relationship("User")
    department = relationship("Department")
    formula = relationship("KPIFormula")
    period = relationship("KPIPeriod", back_populates="records")
    action_plan = relationship("ActionPlan", back_populates="record", uselist=False, cascade=ALL_DELETE_ORPHAN)
    histories = relationship("KPIHistory", back_populates="record", cascade=ALL_DELETE_ORPHAN)

    @property
    def grade(self):
        """API/schema alias for status_bucket (KPIRecordResponse.grade)."""
        return self.status_bucket

    __table_args__ = (
        # User အလိုက် Monthly History အမြန်ဆုံးဆွဲရန်
        Index('idx_kpi_user_period_history', 'user_id', 'period_type', 'period_start'),
        # Department Ranking & Summary အမြန်ဆုံးဆွဲရန်
        Index('idx_kpi_dept_summary', 'department_id', 'period_type', 'period_start'),
        # Super Admin year view: all records of a period type in a date range
        Index('idx_kpi_records_period_lookup', 'period_type', 'period_start'),
        Index(
            'idx_kpi_records_user_period_deleted',
            'user_id',
            'kpi_period_id',
            'is_deleted',
        ),
        Index(
            'uq_active_kpi_record_user_period',
            'user_id',
            'period_type',
            'period_start',
            unique=True,
            postgresql_where="is_deleted = false",
        ),
    )


class KPIAssignment(BaseModel):
    """Task 3.4: Explicit KPI Assignment Linking"""
    __tablename__ = "kpi_assignments"

    department_id = Column(UUID(as_uuid=True), ForeignKey(DEPARTMENTS_ID, ondelete="CASCADE"), nullable=False)
    position_id = Column(UUID(as_uuid=True), ForeignKey(POSITIONS_ID, ondelete="CASCADE"), nullable=False)
    user_id = Column(UUID(as_uuid=True), ForeignKey(USERS_ID, ondelete="SET NULL"), nullable=True, index=True)
    kpi_formula_id = Column(UUID(as_uuid=True), ForeignKey(KPI_FORMULAS_ID, ondelete="CASCADE"), nullable=False, index=True)
    kpi_period_id = Column(UUID(as_uuid=True), ForeignKey("kpi_periods.id", ondelete="CASCADE"), nullable=False, index=True)

    assigned_by_id = Column(UUID(as_uuid=True), ForeignKey(USERS_ID, ondelete=SET_NULL), nullable=True)
    assigned_at = Column(DateTime(timezone=True), nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)

    # Relationships
    department = relationship("Department")
    position = relationship("Position")
    user = relationship("User", foreign_keys=[user_id])
    formula = relationship("KPIFormula")
    period = relationship("KPIPeriod")
    assigner = relationship("User", foreign_keys=[assigned_by_id])

    __table_args__ = (
        # The unique constraint also includes soft-deleted rows, so assignments are restored on reuse.
        UniqueConstraint('user_id', 'kpi_formula_id', 'kpi_period_id', name='uq_kpi_user_formula_period'),
        Index('idx_kpi_assignment_lookup', 'user_id', 'kpi_period_id'),
        Index(
            'idx_kpi_assignments_user_deleted_created',
            'user_id',
            'is_deleted',
            'created_at',
        ),
        Index(
            'idx_kpi_assignments_user_period_deleted',
            'user_id',
            'kpi_period_id',
            'is_deleted',
        ),
    )


class KPIScoringRuleItem(BaseModel):
    """Task 3.5: Normalized KPI Scoring & Deduction Rules Engine"""
    __tablename__ = "kpi_scoring_rule_items"

    formula_id = Column(UUID(as_uuid=True), ForeignKey(KPI_FORMULAS_ID, ondelete="CASCADE"), nullable=False, index=True)

    category_name = Column(String(255), nullable=False) # e.g., "Attendance & Punctuality"
    rule_name = Column(String(255), nullable=False)     # e.g., "ရုံးနောက်ကျခြင်း"
    measure_type = Column(String(50), nullable=False)   # "count" သို့မဟုတ် "percentage"

    operator = Column(String(20), nullable=False)       # ">=", "==", "<", "<=", ">"
    target_value = Column(Float, nullable=False)        # 1.0, 2.0, 95.0
    deduct_score = Column(Float, nullable=False)        # 1.0, 2.0, 4.0

    # Relationships
    formula = relationship("KPIFormula", back_populates="scoring_rules")


class ActionPlan(BaseModel):
    """Task 5.10: Performance Action Plans for Low Scores"""
    __tablename__ = "kpi_action_plans"

    kpi_record_id = Column(UUID(as_uuid=True), ForeignKey("kpi_records.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey(USERS_ID, ondelete="SET NULL"), nullable=True, index=True)

    description = Column(Text, nullable=False)
    target_completion_date = Column(DateTime(timezone=True), nullable=False)
    status = Column(SQLEnum(ActionPlanStatus), default=ActionPlanStatus.DRAFT, nullable=False, index=True)

    manager_feedback = Column(Text, nullable=True)
    reviewed_by_id = Column(UUID(as_uuid=True), ForeignKey(USERS_ID, ondelete=SET_NULL), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    record = relationship("KPIRecord", back_populates="action_plan")
    user = relationship("User", foreign_keys=[user_id])
    reviewer = relationship("User", foreign_keys=[reviewed_by_id])


class KPIHistory(BaseModel):
    """Task 5.7 & 5.15: KPI Calculation Audit Trail"""
    __tablename__ = "kpi_history"

    kpi_record_id = Column(UUID(as_uuid=True), ForeignKey("kpi_records.id", ondelete="CASCADE"), nullable=False, index=True)
    changed_by_id = Column(UUID(as_uuid=True), ForeignKey(USERS_ID, ondelete=SET_NULL), nullable=True)

    old_percentage = Column(Float, nullable=False)
    new_percentage = Column(Float, nullable=False)
    old_weighted_score = Column(Float, nullable=True)
    new_weighted_score = Column(Float, nullable=True)
    old_status = Column(SQLEnum(KPIStatus), nullable=False)
    new_status = Column(SQLEnum(KPIStatus), nullable=False)

    reason = Column(Text, nullable=False)

    # Relationships
    record = relationship("KPIRecord", back_populates="histories")
    changed_by = relationship("User", foreign_keys=[changed_by_id])


class FormulaAuditLog(BaseModel):
    """Enterprise Audit Trail: Formula Modifications"""
    __tablename__ = "formula_audit_logs"

    formula_id = Column(UUID(as_uuid=True), ForeignKey(KPI_FORMULAS_ID, ondelete="CASCADE"), nullable=False, index=True)
    action_by_id = Column(UUID(as_uuid=True), ForeignKey(USERS_ID, ondelete=SET_NULL), nullable=True)
    action = Column(String(50), nullable=False) # "SUBMITTED", "APPROVED", "REJECTED", "ACTIVATED"
    remarks = Column(Text, nullable=True)

    # Relationships
    formula = relationship("KPIFormula")
    action_by = relationship("User", foreign_keys=[action_by_id])


class KpiRule(BaseModel):
    """Task & KPI Category Mapping Matrix"""
    __tablename__ = "kpi_rules"

    department_id = Column(UUID(as_uuid=True), ForeignKey(DEPARTMENTS_ID, ondelete="CASCADE"), nullable=False, index=True)
    position_id = Column(UUID(as_uuid=True), ForeignKey(POSITIONS_ID, ondelete=SET_NULL), nullable=True, index=True)
    level = Column(String(10), nullable=False, index=True)        # 'L0', 'L1', 'L2'
    category_name = Column(String(150), nullable=False)           # 'Cash Book Report', 'Sales Target'
    weight = Column(Float, default=0.0, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False, index=True)

    # Relationships
    department = relationship("Department")
    position = relationship("Position")

    __table_args__ = (
        Index('idx_kpi_rule_lookup', 'department_id', 'position_id', 'level', 'is_active'),
    )


class KpiCategory(BaseModel):
    """Lookup table for KPI categories referenced by tasks.

    ``kind`` (upload simplification, Zenn 2026-12-17) tags what a
    category IS so the upload template can use fixed columns
    (Attendance / Discipline / Target Actual) mapped by kind, never
    by name: ATTENDANCE | DISCIPLINE | TARGET | CUSTOM | TIMELINESS.
    The authoritative copy lives in each formula's ``categories``
    JSON (``KPICategoryConfig.kind``); this column is the registry
    mirror the builder picker reads/writes. Backfilled by name
    heuristic in migration 20261217_category_kind; SA reviews in
    the builder.
    """

    __tablename__ = "kpi_categories"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    name = Column(String(100), nullable=False, unique=True, index=True)
    kind = Column(String(20), nullable=False, default="CUSTOM", server_default="CUSTOM")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(
            "kind IN ('ATTENDANCE', 'DISCIPLINE', 'TARGET', 'CUSTOM', 'TIMELINESS')",
            name="ck_kpi_categories_kind",
        ),
    )


class KpiUploadJobStatus(str, enum.Enum):
    """Lifecycle of an async KPI upload (F6). Terminal states are
    SUCCEEDED / FAILED only; there is no CANCELLED state in v1."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class KpiUploadJob(BaseModel):
    """Receipt for one async KPI workbook upload (F6).

    The request stages the file to MinIO, inserts a QUEUED row and
    returns 202; the scheduler pickup claims it, runs the engine in
    one transaction, and reports the outcome on a separate session —
    so an engine rollback never erases the failure report. The row
    is the receipt only: the KPI records themselves live forever
    under the retention rules. Finished rows are hard-deleted after
    30 days by the daily prune; QUEUED rows are never age-pruned.
    ``period_id`` has NO foreign key on purpose — the job row must
    not couple to the period lifecycle.
    """

    __tablename__ = "kpi_upload_jobs"

    __table_args__ = (
        Index("idx_kpi_upload_jobs_owner_created", "owner_id", "created_at"),
        Index("idx_kpi_upload_jobs_status_created", "status", "created_at"),
        Index("idx_kpi_upload_jobs_status_heartbeat", "status", "last_heartbeat_at"),
    )

    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    owner_name = Column(String(255), nullable=True)
    status = Column(String(20), nullable=False, default=KpiUploadJobStatus.QUEUED.value)
    source_object_key = Column(String(500), nullable=False)
    source_filename = Column(String(255), nullable=False)
    file_size_bytes = Column(Integer, nullable=True)
    content_hash = Column(String(64), nullable=True)
    period_id = Column(UUID(as_uuid=True), nullable=True)
    period_label = Column(String(100), nullable=True)
    rows_total = Column(Integer, nullable=False, default=0)
    rows_processed = Column(Integer, nullable=False, default=0)
    error_code = Column(String(50), nullable=True)
    error_message = Column(Text, nullable=True)
    error_detail = Column(JSON, nullable=True)
    attempt_count = Column(Integer, nullable=False, default=0)
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    last_heartbeat_at = Column(DateTime(timezone=True), nullable=True)


class KpiManualInput(BaseModel):
    """Manual upload inputs for one employee+period (preview diff).

    Append-only HISTORY: one row per applied upload row, written in
    the same transaction that produces the KPI record. The import
    preview (Zenn 2026-12-26) reads the ``is_current`` row to show
    field-level old -> new changes; without stored inputs it could
    only detect record existence. ``values`` is the parsed workbook
    row exactly as applied ({header: value} -- attendance detail,
    discipline, target actual, legacy rule columns alike), keyed
    the same way the preview builds its incoming dict.

    Writer contract: flip the previous current row to
    ``is_current=false`` and insert the new row in ONE transaction;
    the partial unique index guarantees at most one current row per
    user+period. Records created before this table existed have NO
    inputs row -- preview must treat them as unknown-old (changed,
    old=null), never fabricate old values.

    Retention mirrors KPI records: every FK is SET NULL and names
    are snapshotted, so user/period/record/job deletion (upload
    jobs are pruned after 30 days) never erases the input history.
    This table is its own audit trail (who uploaded what file,
    when, with which values); no separate audit row is needed.
    """

    __tablename__ = "kpi_manual_inputs"

    __table_args__ = (
        # At most one CURRENT inputs row per user+period.
        Index(
            "uq_kpi_manual_inputs_current",
            "user_id",
            "kpi_period_id",
            unique=True,
            postgresql_where=text("is_current = true AND user_id IS NOT NULL"),
            sqlite_where=text("is_current = 1 AND user_id IS NOT NULL"),
        ),
        # Preview bulk load: all current inputs for one period.
        Index(
            "idx_kpi_manual_inputs_period_current",
            "kpi_period_id",
            "is_current",
        ),
        Index("idx_kpi_manual_inputs_job", "upload_job_id"),
    )

    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    employee_name = Column(String(255), nullable=False)
    employee_email = Column(String(255), nullable=False, index=True)
    kpi_period_id = Column(UUID(as_uuid=True), ForeignKey("kpi_periods.id", ondelete="SET NULL"), nullable=True, index=True)
    period_label = Column(String(100), nullable=True)
    kpi_record_id = Column(UUID(as_uuid=True), ForeignKey("kpi_records.id", ondelete="SET NULL"), nullable=True)
    upload_job_id = Column(UUID(as_uuid=True), ForeignKey("kpi_upload_jobs.id", ondelete="SET NULL"), nullable=True)
    source_filename = Column(String(255), nullable=True)
    uploaded_by_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    uploaded_by_name = Column(String(255), nullable=True)
    values = Column(JSON, nullable=False)
    values_hash = Column(String(64), nullable=False)
    is_current = Column(Boolean, nullable=False, default=True, server_default="true")
    applied_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
