import enum
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    select,
)
from sqlalchemy.orm import Session, declarative_base, sessionmaker

load_dotenv()

DATABASE_URL = os.getenv(
    "CRMS_DATABASE_URL",
    os.environ["DATABASE_URL"],
)
STORAGE_ROOT = Path(os.getenv("CRMS_STORAGE_ROOT", r"C:\CRMS_Data"))
ORIGINALS_DIR = STORAGE_ROOT / "originals"
ORGANIZED_DIR = STORAGE_ROOT / "organized"
STAGING_DIR = STORAGE_ROOT / "staging"
PREVIEW_CACHE_DIR = STORAGE_ROOT / "previews"

for folder in (ORIGINALS_DIR, ORGANIZED_DIR, STAGING_DIR, PREVIEW_CACHE_DIR):
    folder.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024


def utcnow() -> datetime:
    """Current UTC time, naive, because every timestamp column stores naive UTC (audit T2-8)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _flush_to_disk(path: Path) -> None:
    with path.open("rb+") as f:
        f.flush()
        os.fsync(f.fileno())


def atomic_copy(src: Path, dest: Path, expected_sha256: Optional[str] = None) -> None:
    """Copy src to dest so dest is either absent or complete (audit T1-10).

    The data goes to a temporary file next to dest, is flushed to disk and checked
    against expected_sha256 (when known), and only then renamed into place.
    """
    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copyfile(src, tmp)
        _flush_to_disk(tmp)
        if expected_sha256 and sha256_of(tmp) != expected_sha256:
            raise HTTPException(status_code=409, detail=f"Stored file doesn't match its recorded hash: {src.name}")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".pdf"}
SESSION_MAX_HOURS = 8
SESSION_IDLE_MINUTES = 30
LOCKOUT_THRESHOLD = 5
LOCKOUT_MINUTES = 15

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
    locked_until = Column(DateTime)
    must_change_password = Column(Boolean, default=False, nullable=False)


class SessionRecord(Base):
    __tablename__ = "sessions"
    session_token = Column(String(128), primary_key=True)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    last_seen_at = Column(DateTime, default=utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime)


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
    confirmed_at = Column(DateTime)
    distributed_at = Column(DateTime)
    completed_at = Column(DateTime)
    completed_by = Column(String(36), ForeignKey("users.user_id"))
    created_at = Column(DateTime, default=utcnow, nullable=False)


class BatchChild(Base):
    __tablename__ = "batch_children"
    batch_child_id = Column(String(36), primary_key=True)
    batch_id = Column(String(36), ForeignKey("batches.batch_id"), nullable=False)
    child_id = Column(String(30), ForeignKey("children.child_id"), nullable=False)
    sort_order = Column(Integer, nullable=False)
    work_state = Column(String(20), default="Pending", nullable=False)
    failure_reason = Column(Text)
    processed_by = Column(String(36), ForeignKey("users.user_id"))
    processed_at = Column(DateTime)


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
    uploaded_at = Column(DateTime, default=utcnow)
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
    uploaded_at = Column(DateTime, default=utcnow)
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
    details_json = Column(Text)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class Notification(Base):
    __tablename__ = "notifications"
    notification_id = Column(String(36), primary_key=True)
    recipient_user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    message = Column(Text, nullable=False)
    is_read = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)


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
    updated_at = Column(DateTime)


class BankAccount(Base):
    """Not readable by the API's crms_app login (create_app_role.sql); for the bank-check feature."""

    __tablename__ = "bank_accounts"
    account_id = Column(String(36), primary_key=True)
    child_id = Column(String(30), ForeignKey("children.child_id"), unique=True, nullable=False)
    beneficiary_name = Column(String(150), nullable=False)
    current_holder = Column(String(150))
    current_number = Column(String(50))
    current_branch = Column(String(100))
    proposed_holder = Column(String(150))
    proposed_number = Column(String(50))
    proposed_branch = Column(String(100))
    status = Column(String(30))
    updated_at = Column(DateTime)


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
    verified_at = Column(DateTime)


class DocType(str, enum.Enum):
    """Document categories the API accepts. Add a value here to allow a new one."""

    PHOTO_VERIFICATION = "photo_verification"
    CHILD_PHOTO = "child_photo"
    APPLICATION_FORM = "application_form"
    ACCOUNT_BOOK = "account_book"
    EDUCATION_INFO = "education_info"


class TaskType(str, enum.Enum):
    DOCUMENT_INTAKE = "document_intake"
    PHOTO_VERIFICATION = "photo_verification"


class IntakeMethod(str, enum.Enum):
    FOLDER = "folder"
    SCANNER = "scanner"
    USB_SD = "usb_sd"


_SAFE_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)}


def safe_component(value: str, what: str) -> str:
    """Return value if it is safe to use as one file or folder name, else refuse.

    Only letters, digits, '_' and '-' are allowed, so no separators, no '..',
    no drive letters and nothing Windows treats specially.
    """
    if (
        not isinstance(value, str)
        or not _SAFE_COMPONENT.fullmatch(value)
        or value.upper() in _WINDOWS_RESERVED
    ):
        raise HTTPException(status_code=422, detail=f"Unsafe {what} for a file name")
    return value


def path_inside(base: Path, *parts: str) -> Path:
    """Join parts onto base and refuse any result that escapes base."""
    target = base.joinpath(*parts).resolve()
    if not target.is_relative_to(base.resolve()):
        raise HTTPException(status_code=422, detail="Refusing a path outside the storage folder")
    return target


MIN_PASSWORD_LENGTH = 10


def hash_session_token(token: str) -> str:
    """Sessions are stored by the SHA-256 of their token, so a copy of the
    sessions table can't be used to log in."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def check_new_password(new_password: str, username: str) -> None:
    if len(new_password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=422, detail=f"Password must be at least {MIN_PASSWORD_LENGTH} characters"
        )
    if new_password.strip().lower() == username.strip().lower():
        raise HTTPException(status_code=422, detail="Password must not be the user name")


def hash_password(password: str, iterations: int = 200_000) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: Optional[str]) -> bool:
    if not stored_hash:
        return False
    try:
        algo, iter_s, salt, digest_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iter_s)
        )
        return hmac.compare_digest(dk.hex(), digest_hex)
    except Exception:
        return False


def audit(
    db: Session,
    actor_id: Optional[str],
    action: str,
    entity_type: str,
    entity_id: str,
    details: str = "",
    before: Optional[dict] = None,
    after: Optional[dict] = None,
) -> None:
    """Append an audit entry; details_json is JSON text: {"note", "before", "after"} (audit T2-3)."""
    payload = {"note": details} if details else {}
    if before is not None or after is not None:
        payload.update(before=before, after=after)
    db.add(
        AuditLog(
            actor_user_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details_json=json.dumps(payload, default=str) if payload else None,
        )
    )


def has_region_access(db: Session, user: User, area_code: str) -> bool:
    if user.role == "admin":
        return True
    if user.assigned_cluster == area_code:
        return True
    today = date.today()
    cov = db.execute(
        select(RegionCoverage).where(
            RegionCoverage.user_id == user.user_id,
            RegionCoverage.area_code == area_code,
            RegionCoverage.starts_on <= today,
            RegionCoverage.ends_on >= today,
        )
    ).first()  # overlapping coverage rows are allowed; any one is enough
    return cov is not None


def require_role(user: User, allowed_roles: set[str]) -> None:
    if user.role not in allowed_roles:
        raise HTTPException(status_code=403, detail="Insufficient role permission")


def propose_child_from_filename(db: Session, filename: str, area_code: str) -> Optional[str]:
    stem = Path(filename).stem
    candidates = [part.strip() for part in stem.replace("-", "_").split("_") if part.strip()]
    area = db.execute(select(RegionArea).where(RegionArea.area_code == area_code)).scalar_one_or_none()
    if not area:
        return None
    for token in candidates:
        child = db.execute(
            select(Child).where(Child.child_id == token, Child.area_id == area.id)
        ).scalar_one_or_none()
        if child:
            return child.child_id
    return None


def build_preview(source_path: Path, doc_id: str, size: int) -> Path:
    cache_file = PREVIEW_CACHE_DIR / f"{doc_id}_{size}.jpg"
    if cache_file.exists():
        return cache_file
    if source_path.suffix.lower() == ".pdf":
        raise HTTPException(status_code=422, detail="PDF preview requires PDF renderer; use full download")
    # Written under a temporary name and renamed, so a crash or two requests at once
    # never leave a half-written preview that would then be served from the cache.
    tmp = cache_file.with_name(f".{cache_file.name}.{uuid.uuid4().hex}.tmp")
    try:
        with Image.open(source_path) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail((size, size))
            rgb.save(tmp, format="JPEG", quality=85)
        os.replace(tmp, cache_file)
    except UnidentifiedImageError as err:
        raise HTTPException(status_code=422, detail="File is not a readable image") from err
    finally:
        tmp.unlink(missing_ok=True)
    return cache_file


class LoginRequest(BaseModel):
    username: str
    password: str


class CreateBatchRequest(BaseModel):
    area_code: str
    task_type: TaskType
    reporting_year: int
    intake_method: IntakeMethod


class ConfirmBatchRequest(BaseModel):
    acknowledge_issues: bool = False


class DistributeBatchRequest(BaseModel):
    employee_user_id: str


class MatchUnmatchedRequest(BaseModel):
    child_id: str
    doc_type: DocType = DocType.PHOTO_VERIFICATION


class ConfirmDocumentRequest(BaseModel):
    # Optional correction: confirm the document for a different child of the same region.
    child_id: Optional[str] = None


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class CreateUserRequest(BaseModel):
    username: str
    full_name: str
    role: str
    assigned_cluster: Optional[str] = None
    temporary_password: str


class ResetPasswordRequest(BaseModel):
    temporary_password: str


class SetActiveRequest(BaseModel):
    is_active: bool


USER_ROLES = {"organizer", "employee", "admin"}


class FinishChildRequest(BaseModel):
    outcome: str
    failure_reason: Optional[str] = None


app = FastAPI(title="CRMS Document Receiving & Organizing Service", version="1.0.0")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _bearer_token(authorization: Optional[str]) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing session token")
    return authorization.removeprefix("Bearer ").strip()


def get_session_user(
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    """The signed-in user, even if they still have to change their password."""
    token = _bearer_token(authorization)
    now = utcnow()

    sess = db.execute(
        select(SessionRecord).where(SessionRecord.session_token == hash_session_token(token))
    ).scalar_one_or_none()
    if not sess or sess.revoked_at is not None or sess.expires_at <= now:
        raise HTTPException(status_code=401, detail="Session invalid or expired")
    if (now - sess.last_seen_at) > timedelta(minutes=SESSION_IDLE_MINUTES):
        sess.revoked_at = now
        db.commit()
        raise HTTPException(status_code=401, detail="Session timed out due to inactivity")

    user = db.execute(select(User).where(User.user_id == sess.user_id)).scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User inactive or not found")

    sess.last_seen_at = now
    db.commit()
    return user


def get_current_user(user: User = Depends(get_session_user)) -> User:
    """The signed-in user. Refused until a required password change is done."""
    if user.must_change_password:
        raise HTTPException(status_code=403, detail="Password change required")
    return user


MIN_FREE_DISK_BYTES = 2 * 1024**3


@app.get("/health")
def health(db: Session = Depends(get_db)):
    """Database reachable and enough disk for photos; 503 otherwise, so monitoring notices (audit T2-4)."""
    problems = []
    try:
        db.execute(select(1))
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        problems.append(f"database: {type(exc).__name__}")
    free = shutil.disk_usage(STORAGE_ROOT).free
    if free < MIN_FREE_DISK_BYTES:
        problems.append(f"disk: only {free // 1024**2} MB free under {STORAGE_ROOT}")
    body = {"status": "error" if problems else "ok", "problems": problems, "disk_free_mb": free // 1024**2,
            "timestamp": utcnow().isoformat()}
    if problems:
        raise HTTPException(status_code=503, detail=body)
    return body


@app.post("/session/login")
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    now = utcnow()
    user = db.execute(select(User).where(User.username == payload.username)).scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    if user.locked_until and user.locked_until > now:
        raise HTTPException(status_code=423, detail="Account temporarily locked due to failed attempts")

    if not verify_password(payload.password, user.password_hash):
        user.failed_attempts += 1
        if user.failed_attempts >= LOCKOUT_THRESHOLD:
            user.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
            user.failed_attempts = 0
        audit(db, user.user_id, "LOGIN_FAILED", "user", user.user_id)
        db.commit()
        raise HTTPException(status_code=401, detail="Invalid credentials")

    user.failed_attempts = 0
    user.locked_until = None
    token = secrets.token_urlsafe(48)
    sess = SessionRecord(
        session_token=hash_session_token(token),
        user_id=user.user_id,
        expires_at=now + timedelta(hours=SESSION_MAX_HOURS),
    )
    db.add(sess)
    audit(db, user.user_id, "LOGIN_SUCCESS", "user", user.user_id)
    db.commit()
    return {
        "session_token": token,
        "user_id": user.user_id,
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role,
        "assigned_cluster": user.assigned_cluster,
        "must_change_password": user.must_change_password,
    }


@app.post("/session/logout")
def logout(
    authorization: Optional[str] = Header(default=None),
    user: User = Depends(get_session_user),
    db: Session = Depends(get_db),
):
    token = _bearer_token(authorization)
    sess = db.execute(
        select(SessionRecord).where(SessionRecord.session_token == hash_session_token(token))
    ).scalar_one_or_none()
    if sess:
        sess.revoked_at = utcnow()
    audit(db, user.user_id, "LOGOUT", "user", user.user_id)
    db.commit()
    return {"logged_out": True}


def _revoke_sessions(db: Session, user_id: str, keep_token_hash: Optional[str] = None) -> None:
    now = utcnow()
    for s in db.execute(
        select(SessionRecord).where(SessionRecord.user_id == user_id, SessionRecord.revoked_at.is_(None))
    ).scalars():
        if s.session_token != keep_token_hash:
            s.revoked_at = now


@app.post("/session/change-password")
def change_password(
    payload: ChangePasswordRequest,
    authorization: Optional[str] = Header(default=None),
    user: User = Depends(get_session_user),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.current_password, user.password_hash):
        audit(db, user.user_id, "PASSWORD_CHANGE_FAILED", "user", user.user_id)
        db.commit()
        raise HTTPException(status_code=401, detail="Current password is wrong")
    check_new_password(payload.new_password, user.username)
    if payload.new_password == payload.current_password:
        raise HTTPException(status_code=422, detail="New password must differ from the current one")
    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False
    # Sign out every other session of this user; keep the one making the change.
    _revoke_sessions(db, user.user_id, keep_token_hash=hash_session_token(_bearer_token(authorization)))
    audit(db, user.user_id, "PASSWORD_CHANGED", "user", user.user_id)
    db.commit()
    return {"password_changed": True}


# --- User administration (admin only) ---


def _user_view(u: User) -> dict:
    return {
        "user_id": u.user_id,
        "username": u.username,
        "full_name": u.full_name,
        "role": u.role,
        "assigned_cluster": u.assigned_cluster,
        "is_active": u.is_active,
        "must_change_password": u.must_change_password,
    }


@app.get("/admin/users")
def list_users(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, {"admin"})
    users = db.execute(select(User).order_by(User.username)).scalars().all()
    return [_user_view(u) for u in users]


@app.post("/admin/users")
def create_user(
    payload: CreateUserRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, {"admin"})
    if payload.role not in USER_ROLES:
        raise HTTPException(status_code=422, detail=f"Role must be one of {sorted(USER_ROLES)}")
    if db.execute(select(User).where(User.username == payload.username)).scalar_one_or_none():
        raise HTTPException(status_code=409, detail="User name already taken")
    check_new_password(payload.temporary_password, payload.username)
    new_user = User(
        user_id=str(uuid.uuid4()),
        username=payload.username,
        full_name=payload.full_name,
        role=payload.role,
        assigned_cluster=payload.assigned_cluster,
        is_active=True,
        password_hash=hash_password(payload.temporary_password),
        must_change_password=True,
    )
    db.add(new_user)
    audit(db, user.user_id, "USER_CREATED", "user", new_user.user_id, f"role={payload.role}")
    db.commit()
    return _user_view(new_user)


def _load_user(db: Session, user_id: str) -> User:
    target = db.execute(select(User).where(User.user_id == user_id)).scalar_one_or_none()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    return target


@app.post("/admin/users/{user_id}/reset-password")
def reset_password(
    user_id: str,
    payload: ResetPasswordRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, {"admin"})
    target = _load_user(db, user_id)
    check_new_password(payload.temporary_password, target.username)
    target.password_hash = hash_password(payload.temporary_password)
    target.must_change_password = True
    target.failed_attempts = 0
    target.locked_until = None
    _revoke_sessions(db, target.user_id)
    audit(db, user.user_id, "PASSWORD_RESET", "user", target.user_id)
    db.commit()
    return _user_view(target)


@app.post("/admin/users/{user_id}/active")
def set_user_active(
    user_id: str,
    payload: SetActiveRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, {"admin"})
    target = _load_user(db, user_id)
    if target.user_id == user.user_id and not payload.is_active:
        raise HTTPException(status_code=422, detail="You can't deactivate your own account")
    was_active = target.is_active
    target.is_active = payload.is_active
    if not payload.is_active:
        _revoke_sessions(db, target.user_id)
    audit(db, user.user_id, "USER_ACTIVATED" if payload.is_active else "USER_DEACTIVATED", "user", target.user_id,
          before={"is_active": was_active}, after={"is_active": target.is_active})
    db.commit()
    return _user_view(target)


@app.get("/children/{child_id}")
def lookup_child(
    child_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Look a Child ID up in the registry, so the desktop never confirms an invented ID."""
    require_role(user, {"organizer", "employee", "admin"})
    child = db.execute(select(Child).where(Child.child_id == child_id)).scalar_one_or_none()
    area = (
        db.execute(select(RegionArea).where(RegionArea.id == child.area_id)).scalar_one_or_none()
        if child
        else None
    )
    # Same answer for "doesn't exist" and "not your region", so IDs outside the
    # user's regions can't be probed.
    if not child or not area or not has_region_access(db, user, area.area_code):
        raise HTTPException(status_code=404, detail="Child not found in your regions")
    audit(db, user.user_id, "CHILD_VIEWED", "child", child.child_id)  # sensitive read (audit T2-3)
    db.commit()
    return {
        "child_id": child.child_id,
        "area_code": area.area_code,
        "full_name": child.full_name,
        "status": child.status,
    }


@app.post("/batches")
def create_draft_batch(
    payload: CreateBatchRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, {"organizer"})
    if not has_region_access(db, user, payload.area_code):
        raise HTTPException(status_code=403, detail="Region access denied")

    batch_id = str(uuid.uuid4())
    batch = Batch(
        batch_id=batch_id,
        area_code=payload.area_code,
        task_type=payload.task_type.value,
        reporting_year=payload.reporting_year,
        intake_method=payload.intake_method.value,
        stage="Draft",
    )
    db.add(batch)

    late_photos = db.execute(
        select(UnmatchedPhoto).where(
            UnmatchedPhoto.area_code == payload.area_code,
            UnmatchedPhoto.reporting_year == payload.reporting_year,
            UnmatchedPhoto.is_resolved.is_(True),
            UnmatchedPhoto.matched_child_id.is_not(None),
        )
    ).scalars().all()

    pulled_count = 0
    for up in late_photos:
        doc_id = str(uuid.uuid4())
        std_name = (
            f"{safe_component(up.matched_child_id, 'child ID')}_{payload.reporting_year}_{doc_id[:8]}"
            f"{Path(up.storage_path).suffix.lower()}"
        )
        db.add(
            DocumentPhoto(
                doc_id=doc_id,
                child_id=up.matched_child_id,
                reporting_year=payload.reporting_year,
                doc_type="photo_verification",
                original_filename=up.original_filename,
                standardized_filename=std_name,
                storage_path=up.storage_path,
                revision_number=1,
                is_active_revision=True,
                batch_id=batch_id,
                match_status="confirmed",
            )
        )
        db.delete(up)
        pulled_count += 1

    audit(db, user.user_id, "BATCH_CREATED", "batch", batch_id, f"pulled_late={pulled_count}")
    db.commit()
    return {"batch_id": batch_id, "stage": batch.stage, "pulled_late_photos": pulled_count}


@app.post("/batches/{batch_id}/documents")
async def upload_document(
    batch_id: str,
    doc_type: DocType = Form(...),
    file: UploadFile = File(...),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, {"organizer"})
    batch = db.execute(select(Batch).where(Batch.batch_id == batch_id)).scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    if not has_region_access(db, user, batch.area_code):
        raise HTTPException(status_code=403, detail="Region access denied")
    if batch.stage != "Draft":
        raise HTTPException(status_code=422, detail="Documents can only be uploaded to a Draft batch")

    if idempotency_key:
        existing = db.execute(
            select(DocumentPhoto).where(DocumentPhoto.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if existing:
            return {
                "doc_id": existing.doc_id,
                "status": "idempotent_replay",
                "match_status": existing.match_status,
            }

    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=422, detail="Unsupported file type")

    staged_file = STAGING_DIR / f"{uuid.uuid4()}{ext}"
    final_original_path: Optional[Path] = None
    hasher = hashlib.sha256()
    total_bytes = 0

    try:
        with staged_file.open("wb") as out:
            while chunk := await file.read(1024 * 256):
                total_bytes += len(chunk)
                if total_bytes > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=422, detail="File exceeds size limit")
                hasher.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())

        if ext != ".pdf":
            with Image.open(staged_file) as im:
                im.verify()

        sha_hex = hasher.hexdigest()
        proposed_child_id = propose_child_from_filename(db, file.filename or "", batch.area_code)
        final_original_path = ORIGINALS_DIR / f"{uuid.uuid4()}{ext}"
        os.replace(staged_file, final_original_path)  # same volume, so the rename is atomic

        if proposed_child_id:
            doc_id = str(uuid.uuid4())
            std_name = (
                f"{safe_component(proposed_child_id, 'child ID')}_{batch.reporting_year}"
                f"_{doc_type.value}_{doc_id[:8]}{ext}"
            )
            doc = DocumentPhoto(
                doc_id=doc_id,
                child_id=proposed_child_id,
                reporting_year=batch.reporting_year,
                doc_type=doc_type.value,
                original_filename=file.filename or "unknown",
                standardized_filename=std_name,
                storage_path=str(final_original_path),
                revision_number=1,
                is_active_revision=True,
                batch_id=batch.batch_id,
                match_status="suggested",
                idempotency_key=idempotency_key,
                sha256_hash=sha_hex,
            )
            db.add(doc)
            audit(
                db,
                user.user_id,
                "DOC_UPLOADED_SUGGESTED",
                "document_photo",
                doc_id,
                f"child={proposed_child_id}",
            )
            db.commit()
            return {
                "doc_id": doc_id,
                "match_status": "suggested",
                "suggested_child_id": proposed_child_id,
            }

        unmatched_id = str(uuid.uuid4())
        db.add(
            UnmatchedPhoto(
                id=unmatched_id,
                original_filename=file.filename or "unknown",
                storage_path=str(final_original_path),
                area_code=batch.area_code,
                reporting_year=batch.reporting_year,
                reason="No matching child ID in filename for region",
                uploaded_by=user.user_id,
                is_resolved=False,
            )
        )
        audit(db, user.user_id, "PHOTO_UNMATCHED_QUEUED", "unmatched_photo", unmatched_id)
        db.commit()
        return {"unmatched_photo_id": unmatched_id, "match_status": "unmatched"}

    except BaseException:
        # Nothing was saved in the database, so no file may stay behind either:
        # an original without a row would never be shown, matched or backed up as such.
        db.rollback()
        staged_file.unlink(missing_ok=True)
        if final_original_path is not None:
            final_original_path.unlink(missing_ok=True)
        raise


@app.post("/unmatched-photos/{photo_id}/match")
def match_unmatched_photo(
    photo_id: str,
    payload: MatchUnmatchedRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, {"organizer"})
    up = db.execute(select(UnmatchedPhoto).where(UnmatchedPhoto.id == photo_id)).scalar_one_or_none()
    if not up:
        raise HTTPException(status_code=404, detail="Unmatched photo not found")
    if not has_region_access(db, user, up.area_code):
        raise HTTPException(status_code=403, detail="Region access denied")

    child = db.execute(select(Child).where(Child.child_id == payload.child_id)).scalar_one_or_none()
    if not child:
        raise HTTPException(status_code=404, detail="Child not found")
    child_area = db.execute(select(RegionArea).where(RegionArea.id == child.area_id)).scalar_one_or_none()
    child_area_code = child_area.area_code if child_area else None
    if child_area_code != up.area_code:
        # A photo uploaded for one region may only be linked to a child of that region.
        audit(
            db,
            user.user_id,
            "LATE_PHOTO_MATCH_DENIED",
            "unmatched_photo",
            photo_id,
            f"child={child.child_id} child_area={child_area_code} photo_area={up.area_code}",
        )
        db.commit()
        raise HTTPException(status_code=403, detail="Child belongs to a different region than the photo")

    up.matched_child_id = child.child_id
    up.is_resolved = True
    audit(
        db,
        user.user_id,
        "LATE_PHOTO_MATCHED",
        "unmatched_photo",
        photo_id,
        f"child={child.child_id}",
    )
    db.commit()
    return {"unmatched_photo_id": photo_id, "matched_child_id": child.child_id, "is_resolved": True}


@app.post("/documents/{doc_id}/confirm")
def confirm_document(
    doc_id: str,
    payload: ConfirmDocumentRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Confirm one suggested document-to-child link, after a person has checked it."""
    require_role(user, {"organizer"})
    doc = db.execute(
        select(DocumentPhoto).where(DocumentPhoto.doc_id == doc_id).with_for_update()
    ).scalar_one_or_none()
    if not doc or not doc.batch_id:
        raise HTTPException(status_code=404, detail="Document not found")
    batch = db.execute(select(Batch).where(Batch.batch_id == doc.batch_id)).scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    if not has_region_access(db, user, batch.area_code):
        raise HTTPException(status_code=403, detail="Region access denied")
    if batch.stage != "Draft":
        raise HTTPException(status_code=409, detail="Documents can only be confirmed while the batch is a Draft")
    if doc.match_status == "confirmed" and not payload.child_id:
        return {"doc_id": doc.doc_id, "child_id": doc.child_id, "match_status": doc.match_status}

    previous_child, previous_status = doc.child_id, doc.match_status
    if payload.child_id and payload.child_id != doc.child_id:
        child = db.execute(select(Child).where(Child.child_id == payload.child_id)).scalar_one_or_none()
        if not child:
            raise HTTPException(status_code=404, detail="Child not found")
        area = db.execute(select(RegionArea).where(RegionArea.id == child.area_id)).scalar_one_or_none()
        if not area or area.area_code != batch.area_code:
            raise HTTPException(status_code=403, detail="Child belongs to a different region than the batch")
        doc.child_id = child.child_id
        doc.standardized_filename = (
            f"{safe_component(child.child_id, 'child ID')}_{doc.reporting_year}"
            f"_{safe_component(doc.doc_type, 'document type')}_{doc.doc_id[:8]}"
            f"{Path(doc.standardized_filename).suffix.lower()}"
        )

    doc.match_status = "confirmed"
    audit(
        db,
        user.user_id,
        "DOC_CONFIRMED",
        "document_photo",
        doc.doc_id,
        before={"child_id": previous_child, "match_status": previous_status},
        after={"child_id": doc.child_id, "match_status": doc.match_status},
    )
    db.commit()
    return {"doc_id": doc.doc_id, "child_id": doc.child_id, "match_status": doc.match_status}


@app.post("/batches/{batch_id}/confirm")
def confirm_batch(
    batch_id: str,
    payload: ConfirmBatchRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, {"organizer"})
    batch = db.execute(
        select(Batch).where(Batch.batch_id == batch_id).with_for_update()
    ).scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    if not has_region_access(db, user, batch.area_code):
        raise HTTPException(status_code=403, detail="Region access denied")
    if batch.stage != "Draft":
        raise HTTPException(status_code=409, detail="Only Draft batches can be confirmed")

    docs = db.execute(select(DocumentPhoto).where(DocumentPhoto.batch_id == batch_id)).scalars().all()
    confirmed = [d for d in docs if d.match_status == "confirmed"]
    unconfirmed = [d for d in docs if d.match_status != "confirmed"]
    if not confirmed:
        raise HTTPException(
            status_code=422,
            detail="Batch needs at least one document confirmed one by one before the batch can be confirmed",
        )
    if unconfirmed and not payload.acknowledge_issues:
        raise HTTPException(
            status_code=422,
            detail=f"{len(unconfirmed)} document(s) are not yet confirmed; acknowledge issues to proceed without them",
        )

    # Acknowledging issues never turns a suggestion into a confirmed link. Unconfirmed
    # documents keep their status, are not copied to the organized folder, and are
    # not handed to employees (see distribute_batch and get_next_child).
    area_dir = safe_component(batch.area_code, "area code")
    batch_org_dir = path_inside(ORGANIZED_DIR, area_dir, str(batch.reporting_year), batch.batch_id)
    missing = [d.doc_id for d in confirmed if not Path(d.storage_path).is_file()]
    if missing:
        raise HTTPException(
            status_code=409,
            detail={"message": "Original files are missing for confirmed documents", "doc_ids": missing},
        )
    batch_org_dir.mkdir(parents=True, exist_ok=True)
    for d in confirmed:
        dest = path_inside(batch_org_dir, d.standardized_filename)
        atomic_copy(Path(d.storage_path), dest, d.sha256_hash)

    previous_stage = batch.stage
    batch.stage = "Confirmed"
    batch.issues_acknowledged = payload.acknowledge_issues or not unconfirmed
    batch.confirmed_at = utcnow()
    audit(
        db,
        user.user_id,
        "BATCH_CONFIRMED",
        "batch",
        batch_id,
        f"confirmed_docs={len(confirmed)} left_unconfirmed={len(unconfirmed)}",
        before={"stage": previous_stage},
        after={"stage": batch.stage, "issues_acknowledged": batch.issues_acknowledged},
    )
    db.commit()
    return {
        "batch_id": batch_id,
        "stage": batch.stage,
        "confirmed_docs": len(confirmed),
        "unconfirmed_docs": len(unconfirmed),
    }


@app.post("/batches/{batch_id}/distribute")
def distribute_batch(
    batch_id: str,
    payload: DistributeBatchRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, {"organizer"})
    batch = db.execute(
        select(Batch).where(Batch.batch_id == batch_id).with_for_update()
    ).scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    if not has_region_access(db, user, batch.area_code):
        raise HTTPException(status_code=403, detail="Region access denied")
    if batch.stage != "Confirmed":
        raise HTTPException(status_code=409, detail="Batch must be Confirmed and can only be distributed once")

    employee = db.execute(select(User).where(User.user_id == payload.employee_user_id)).scalar_one_or_none()
    if not employee or not employee.is_active or employee.role != "employee":
        raise HTTPException(status_code=422, detail="Target user must be an active regional employee")
    if not has_region_access(db, employee, batch.area_code):
        raise HTTPException(status_code=422, detail="Employee is not assigned to batch region")

    docs = db.execute(
        select(DocumentPhoto).where(
            DocumentPhoto.batch_id == batch_id, DocumentPhoto.match_status == "confirmed"
        )
    ).scalars().all()
    ordered_children = sorted({d.child_id for d in docs if d.child_id})
    if not ordered_children:
        raise HTTPException(status_code=422, detail="No children found in batch")

    for idx, cid in enumerate(ordered_children, start=1):
        db.add(
            BatchChild(
                batch_child_id=str(uuid.uuid4()),
                batch_id=batch.batch_id,
                child_id=cid,
                sort_order=idx,
                work_state="Pending",
            )
        )

    before = {"stage": batch.stage, "assigned_user_id": batch.assigned_user_id}
    batch.stage = "Distributed"
    batch.work_status = "Not Started"
    batch.assigned_user_id = employee.user_id
    batch.distributed_at = utcnow()

    db.add(
        Notification(
            notification_id=str(uuid.uuid4()),
            recipient_user_id=employee.user_id,
            message=(
                f"Batch {batch.batch_id[:8]} ({batch.area_code}, {batch.reporting_year}) "
                f"assigned with {len(ordered_children)} children."
            ),
        )
    )
    audit(
        db,
        user.user_id,
        "BATCH_DISTRIBUTED",
        "batch",
        batch_id,
        f"children={len(ordered_children)}",
        before=before,
        after={"stage": batch.stage, "assigned_user_id": batch.assigned_user_id},
    )
    db.commit()
    return {
        "batch_id": batch_id,
        "stage": batch.stage,
        "work_status": batch.work_status,
        "assigned_user_id": employee.user_id,
        "child_count": len(ordered_children),
    }


@app.get("/employee/batches/{batch_id}/next-child")
def get_next_child(
    batch_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, {"employee"})
    batch = db.execute(
        select(Batch).where(Batch.batch_id == batch_id).with_for_update()
    ).scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    if batch.assigned_user_id != user.user_id and not has_region_access(db, user, batch.area_code):
        raise HTTPException(status_code=403, detail="Not authorized for this batch")
    if batch.stage != "Distributed":
        raise HTTPException(status_code=422, detail="Batch is not active for work")

    if batch.work_status == "Not Started":
        batch.work_status = "In Progress"

    next_item = db.execute(
        select(BatchChild)
        .where(BatchChild.batch_id == batch_id, BatchChild.work_state == "Pending")
        .order_by(BatchChild.sort_order.asc())
    ).scalars().first()

    if not next_item:
        db.commit()
        return {"completed_all_children": True, "next_child": None}

    docs = db.execute(
        select(DocumentPhoto).where(
            DocumentPhoto.batch_id == batch_id,
            DocumentPhoto.child_id == next_item.child_id,
            DocumentPhoto.is_active_revision.is_(True),
            DocumentPhoto.match_status == "confirmed",
        )
    ).scalars().all()

    db.commit()
    return {
        "batch_child_id": next_item.batch_child_id,
        "child_id": next_item.child_id,
        "documents": [
            {
                "doc_id": d.doc_id,
                "doc_type": d.doc_type,
                "standardized_filename": d.standardized_filename,
                "preview_url": f"/files/{d.doc_id}/preview?size=600",
            }
            for d in docs
        ],
    }


@app.post("/employee/batch-children/{batch_child_id}/finish")
def finish_child(
    batch_child_id: str,
    payload: FinishChildRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, {"employee"})
    item = db.execute(
        select(BatchChild).where(BatchChild.batch_child_id == batch_child_id).with_for_update()
    ).scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="Batch child item not found")
    batch = db.execute(select(Batch).where(Batch.batch_id == item.batch_id)).scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    # Same rule as get_next_child: the assigned employee, or an employee with
    # access to the batch's region (home region or an active coverage period).
    if batch.assigned_user_id != user.user_id and not has_region_access(db, user, batch.area_code):
        raise HTTPException(status_code=403, detail="Not authorized for this batch")
    if batch.stage != "Distributed":
        raise HTTPException(status_code=422, detail="Batch is not active for work")
    if item.work_state != "Pending":
        raise HTTPException(status_code=409, detail="Child item has already been processed; refresh queue")

    previous_state = item.work_state
    outcome = payload.outcome.lower()
    if outcome == "done":
        item.work_state = "Done"
    elif outcome == "failed":
        if not payload.failure_reason:
            raise HTTPException(status_code=422, detail="Failure reason is required when marking Failed")
        item.work_state = "Failed"
        item.failure_reason = payload.failure_reason
    else:
        raise HTTPException(status_code=422, detail="Outcome must be 'done' or 'failed'")

    item.processed_by = user.user_id
    item.processed_at = utcnow()
    audit(
        db,
        user.user_id,
        f"CHILD_{item.work_state.upper()}",
        "batch_child",
        item.batch_child_id,
        f"child={item.child_id}",
        before={"work_state": previous_state},
        after={"work_state": item.work_state, "failure_reason": item.failure_reason},
    )
    db.commit()
    return {"batch_child_id": item.batch_child_id, "work_state": item.work_state}


@app.get("/files/{doc_id}/preview")
def get_preview(
    doc_id: str,
    size: int = 240,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if size not in {160, 240, 600, 1024}:
        raise HTTPException(status_code=422, detail="Invalid preview size")
    doc = db.execute(select(DocumentPhoto).where(DocumentPhoto.doc_id == doc_id)).scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    child = db.execute(select(Child).where(Child.child_id == doc.child_id)).scalar_one_or_none()
    area = db.execute(select(RegionArea).where(RegionArea.id == child.area_id)).scalar_one_or_none() if child else None
    if area and not has_region_access(db, user, area.area_code):
        raise HTTPException(status_code=403, detail="Region access denied")

    preview_path = build_preview(Path(doc.storage_path), doc.doc_id, size)
    return FileResponse(path=str(preview_path), media_type="image/jpeg")
