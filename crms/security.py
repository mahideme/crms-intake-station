"""Passwords, sessions, roles, region access and the audit log."""

import hashlib
import hmac
import json
import secrets
from datetime import date, timedelta
from typing import Optional

from fastapi import Depends, Header, HTTPException
from sqlalchemy import (
    select,
)
from sqlalchemy.orm import Session

from crms.config import MIN_PASSWORD_LENGTH, SESSION_IDLE_MINUTES
from crms.db import AuditLog, RegionCoverage, SessionLocal, SessionRecord, User, utcnow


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
    """Append an audit entry; details_json is JSONB: {"note", "before", "after"} (audit T2-3)."""
    payload = {"note": details} if details else {}
    if before is not None or after is not None:
        payload.update(before=before, after=after)
    db.add(
        AuditLog(
            actor_user_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details_json=json.loads(json.dumps(payload, default=str)) if payload else None,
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

def revoke_sessions(db: Session, user_id: str, keep_token_hash: Optional[str] = None) -> None:
    now = utcnow()
    for s in db.execute(
        select(SessionRecord).where(SessionRecord.user_id == user_id, SessionRecord.revoked_at.is_(None))
    ).scalars():
        if s.session_token != keep_token_hash:
            s.revoked_at = now
