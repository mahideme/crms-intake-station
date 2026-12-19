"""Database engine, session factory and the table models."""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    create_engine,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import declarative_base, sessionmaker

from crms.config import DATABASE_URL


def utcnow() -> datetime:
    """Current time in UTC, time-zone aware; every timestamp column is timestamptz (audit T2-8)."""
    return datetime.now(timezone.utc)

engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()


class RegionArea(Base):
    __tablename__ = "region_areas"
    id = Column(Integer, primary_key=True)
    macro_region = Column(String(50), nullable=False)
    zone = Column(String(100))
    woreda = Column(String(100))
    area_code = Column(String(10), unique=True, nullable=False)
    is_active = Column(Boolean, default=True)


class User(Base):
    __tablename__ = "users"
    user_id = Column(String(36), primary_key=True)
    username = Column(String(50), unique=True, nullable=False)
    full_name = Column(String(100), nullable=False)
    role = Column(String(30), nullable=False)
    assigned_cluster = Column(String(50))
    is_active = Column(Boolean, default=True)
    password_hash = Column(String(255))
    failed_attempts = Column(Integer, default=0, nullable=False)
    locked_until = Column(DateTime(timezone=True))
    must_change_password = Column(Boolean, default=False, nullable=False)


class SessionRecord(Base):
    __tablename__ = "sessions"
    session_token = Column(String(128), primary_key=True)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True))


class Child(Base):
    __tablename__ = "children"
    child_id = Column(String(30), primary_key=True)
    area_id = Column(Integer, ForeignKey("region_areas.id"), nullable=False)
    woreda = Column(String(100))
    kebele = Column(String(100))
    full_name = Column(String(150), nullable=False)
    status = Column(String(20))
    sex = Column(String(10))
    birth_date = Column(Date)
    registration_date = Column(Date)


class Batch(Base):
    __tablename__ = "batches"
    batch_id = Column(String(36), primary_key=True)
    area_code = Column(String(10), ForeignKey("region_areas.area_code"), nullable=False)
    task_type = Column(String(50), nullable=False)
    reporting_year = Column(Integer, nullable=False)
    intake_method = Column(String(30), nullable=False)
    stage = Column(String(20), default="Draft", nullable=False)
    work_status = Column(String(20))
    assigned_user_id = Column(String(36), ForeignKey("users.user_id"))
    issues_acknowledged = Column(Boolean, default=False, nullable=False)
    confirmed_at = Column(DateTime(timezone=True))
    distributed_at = Column(DateTime(timezone=True))
    completed_at = Column(DateTime(timezone=True))
    completed_by = Column(String(36), ForeignKey("users.user_id"))
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class BatchChild(Base):
    __tablename__ = "batch_children"
    batch_child_id = Column(String(36), primary_key=True)
    batch_id = Column(String(36), ForeignKey("batches.batch_id"), nullable=False)
    child_id = Column(String(30), ForeignKey("children.child_id"), nullable=False)
    sort_order = Column(Integer, nullable=False)
    work_state = Column(String(20), default="Pending", nullable=False)
    failure_reason = Column(Text)
    processed_by = Column(String(36), ForeignKey("users.user_id"))
    processed_at = Column(DateTime(timezone=True))


class DocumentPhoto(Base):
    __tablename__ = "document_photos"
    doc_id = Column(String(36), primary_key=True)
    child_id = Column(String(30), ForeignKey("children.child_id"), nullable=False)
    reporting_year = Column(Integer, nullable=False)
    doc_type = Column(String(30), nullable=False)
    original_filename = Column(String(255), nullable=False)
    standardized_filename = Column(String(255), nullable=False)
    storage_path = Column(String(500), nullable=False)
    revision_number = Column(Integer, default=1)
    is_active_revision = Column(Boolean, default=True)
    uploaded_at = Column(DateTime(timezone=True), default=utcnow)
    batch_id = Column(String(36), ForeignKey("batches.batch_id"))
    match_status = Column(String(20), default="unassociated", nullable=False)
    idempotency_key = Column(String(100), unique=True)
    sha256_hash = Column(String(64))


class UnmatchedPhoto(Base):
    __tablename__ = "unmatched_photos"
    id = Column(String(36), primary_key=True)
    original_filename = Column(String(255), nullable=False)
    storage_path = Column(String(500), nullable=False)
    area_code = Column(String(20), nullable=False)
    reporting_year = Column(Integer, nullable=False)
    reason = Column(String(255))
    uploaded_by = Column(String(50))
    uploaded_at = Column(DateTime(timezone=True), default=utcnow)
    is_resolved = Column(Boolean, default=False)
    matched_child_id = Column(String(30))


class RegionCoverage(Base):
    __tablename__ = "region_coverage"
    coverage_id = Column(String(36), primary_key=True)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    area_code = Column(String(10), ForeignKey("region_areas.area_code"), nullable=False)
    starts_on = Column(Date, nullable=False)
    ends_on = Column(Date, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    audit_id = Column(Integer, primary_key=True, autoincrement=True)
    actor_user_id = Column(String(36), ForeignKey("users.user_id"))
    action = Column(String(80), nullable=False)
    entity_type = Column(String(50), nullable=False)
    entity_id = Column(String(64), nullable=False)
    details_json = Column(JSONB(none_as_null=True))
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Notification(Base):
    __tablename__ = "notifications"
    notification_id = Column(String(36), primary_key=True)
    recipient_user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    message = Column(Text, nullable=False)
    is_read = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class AnnualRecord(Base):
    __tablename__ = "annual_records"
    annual_id = Column(String(36), primary_key=True)
    child_id = Column(String(30), ForeignKey("children.child_id"), nullable=False)
    reporting_year = Column(Integer, nullable=False)
    child_age = Column(Integer)
    health_status = Column(String(100))
    education_level = Column(String(100))
    school_name = Column(String(150))
    father_name = Column(String(150))
    mother_name = Column(String(150))
    guardian_name = Column(String(150))
    means_of_income = Column(String(150))
    collector_name = Column(String(100))
    remarks = Column(Text)
    data_status = Column(String(20))
    updated_at = Column(DateTime(timezone=True))


class ChildCode(Base):
    """A Child ID the child had before a transfer (audit T1-4)."""
    __tablename__ = "child_codes"
    code_id = Column(Integer, primary_key=True, autoincrement=True)
    child_id = Column(String(30), ForeignKey("children.child_id", onupdate="CASCADE"), nullable=False)
    old_code = Column(String(30), nullable=False, unique=True)
    old_area_code = Column(String(20), nullable=False)
    retired_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    reason = Column(Text, nullable=False)
    changed_by = Column(String(36), ForeignKey("users.user_id"))


class BankAccount(Base):
    """Bank details (audit T3-4). Numbers are only stored encrypted (crms/bank_crypto.py).

    The plain-text columns current_number / proposed_number are left out on purpose: only the
    import and scripts/encrypt_bank_numbers.py touch them, and the API login may not read them."""

    __tablename__ = "bank_accounts"
    account_id = Column(String(36), primary_key=True)
    child_id = Column(String(30), ForeignKey("children.child_id", onupdate="CASCADE"), unique=True, nullable=False)
    beneficiary_name = Column(String(150), nullable=False)
    current_holder = Column(String(150))
    current_branch = Column(String(100))
    current_number_enc = Column(LargeBinary)
    current_last4 = Column(String(4))
    current_number_hash = Column(String(64))
    proposed_holder = Column(String(150))
    proposed_branch = Column(String(100))
    proposed_number_enc = Column(LargeBinary)
    proposed_last4 = Column(String(4))
    proposed_by = Column(String(36), ForeignKey("users.user_id"))
    proposed_at = Column(DateTime(timezone=True))
    checked_by = Column(String(36), ForeignKey("users.user_id"))
    checked_at = Column(DateTime(timezone=True))
    check_note = Column(Text)
    status = Column(String(30))
    updated_at = Column(DateTime(timezone=True))


class PhotoVerification(Base):
    __tablename__ = "photo_verifications"
    verification_id = Column(String(36), primary_key=True)
    annual_id = Column(String(36), ForeignKey("annual_records.annual_id"), nullable=False)
    current_photo_id = Column(String(36), ForeignKey("document_photos.doc_id"))
    reference_photo_id = Column(String(36), ForeignKey("document_photos.doc_id"))
    status = Column(String(30))
    failure_reason = Column(String(100))
    remarks = Column(Text)
    verified_by = Column(String(36), ForeignKey("users.user_id"))
    verified_at = Column(DateTime(timezone=True))
