"""Health, login, logout and password change."""

import json
import secrets
import shutil
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import (
    select,
)
from sqlalchemy.orm import Session

from crms.config import (
    LOCKOUT_MINUTES,
    LOCKOUT_THRESHOLD,
    LOG_DIR,
    MIN_FREE_DISK_BYTES,
    SESSION_MAX_HOURS,
    STORAGE_ROOT,
)
from crms.db import SessionRecord, User, utcnow
from crms.schemas import ChangePasswordRequest, LoginRequest, LoginResponse
from crms.security import (
    _bearer_token,
    audit,
    check_new_password,
    get_db,
    get_session_user,
    hash_password,
    hash_session_token,
    revoke_sessions,
    verify_password,
)

router = APIRouter()

def last_backup() -> dict:
    """What scripts/maintenance.py backup recorded last night, for the Dashboard. Never an error here:
    a missing backup must not stop people working, but staff should see it."""
    try:
        record = json.loads((LOG_DIR / "last-backup.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"set_up": False, "ok": False, "last_ok": None, "message": "No backup has run yet."}
    return {"set_up": True, "ok": bool(record.get("ok")), "last_ok": record.get("last_ok"),
            "message": str(record.get("message", ""))}


@router.get("/health")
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
            "timestamp": utcnow().isoformat(), "backup": last_backup()}
    if problems:
        raise HTTPException(status_code=503, detail=body)
    return body


@router.post("/session/login", response_model=LoginResponse)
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


@router.post("/session/logout")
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





@router.post("/session/change-password")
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
    revoke_sessions(db, user.user_id, keep_token_hash=hash_session_token(_bearer_token(authorization)))
    audit(db, user.user_id, "PASSWORD_CHANGED", "user", user.user_id)
    db.commit()
    return {"password_changed": True}
