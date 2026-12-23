"""User administration (admin only)."""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import (
    select,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from crms.config import USER_ROLES
from crms.db import Batch, RegionArea, User
from crms.schemas import (
    ChangeRoleRequest,
    CreateAreaRequest,
    CreateUserRequest,
    ResetPasswordRequest,
    SetActiveRequest,
)
from crms.security import (
    audit,
    check_new_password,
    get_current_user,
    get_db,
    hash_password,
    require_role,
    revoke_sessions,
)

router = APIRouter()

# --- User administration (admin only) ---


def _commit_new(db: Session, taken: str) -> None:
    """Commit a new row; 409 when another admin saved the same name a moment earlier."""
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=taken) from exc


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


def _check_role_and_area(db: Session, role: str, area_code: Optional[str]) -> Optional[str]:
    """The area to save for this role; 422 if the role or area can't be used."""
    if role not in USER_ROLES:
        raise HTTPException(status_code=422, detail=f"Role must be one of {sorted(USER_ROLES)}")
    area = (area_code or "").strip().upper() or None
    if role != "admin" and not area:
        raise HTTPException(status_code=422, detail="Organizers and employees need an area code")
    if area and not db.execute(select(RegionArea).where(RegionArea.area_code == area,
                                               RegionArea.is_active.is_(True))).scalar_one_or_none():
        raise HTTPException(status_code=422, detail=f"Unknown or inactive area code {area}")
    return area


def _keep_one_admin(db: Session, target: User) -> None:
    """409 if target is the last active admin. Locks the admins, so two admins removing each other at the same
    moment can't leave CRMS without one."""
    admins = db.execute(select(User.user_id).where(User.role == "admin", User.is_active.is_(True))
                        .order_by(User.user_id).with_for_update()).scalars().all()
    if set(admins) == {target.user_id}:
        raise HTTPException(status_code=409, detail="This is the only active admin")


@router.get("/admin/users")
def list_users(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, {"admin"})
    users = db.execute(select(User).order_by(User.username)).scalars().all()
    return [_user_view(u) for u in users]


@router.post("/admin/users")
def create_user(
    payload: CreateUserRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, {"admin"})
    if db.execute(select(User).where(User.username == payload.username)).scalar_one_or_none():
        raise HTTPException(status_code=409, detail="User name already taken")
    check_new_password(payload.temporary_password, payload.username)
    area = _check_role_and_area(db, payload.role, payload.assigned_cluster)
    new_user = User(
        user_id=str(uuid.uuid4()),
        username=payload.username,
        full_name=payload.full_name,
        role=payload.role,
        assigned_cluster=area,
        is_active=True,
        password_hash=hash_password(payload.temporary_password),
        must_change_password=True,
    )
    db.add(new_user)
    audit(db, user.user_id, "USER_CREATED", "user", new_user.user_id, f"role={payload.role}")
    _commit_new(db, "User name already taken")
    return _user_view(new_user)


def _load_user(db: Session, user_id: str) -> User:
    target = db.execute(select(User).where(User.user_id == user_id)).scalar_one_or_none()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    return target


@router.post("/admin/users/{user_id}/reset-password")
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
    revoke_sessions(db, target.user_id)
    audit(db, user.user_id, "PASSWORD_RESET", "user", target.user_id)
    db.commit()
    return _user_view(target)


@router.post("/admin/users/{user_id}/active")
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
    if not payload.is_active:
        _keep_one_admin(db, target)
    was_active = target.is_active
    target.is_active = payload.is_active
    if not payload.is_active:
        revoke_sessions(db, target.user_id)
    audit(db, user.user_id, "USER_ACTIVATED" if payload.is_active else "USER_DEACTIVATED", "user", target.user_id,
          before={"is_active": was_active}, after={"is_active": target.is_active})
    db.commit()
    return _user_view(target)


@router.post("/admin/users/{user_id}/role")
def change_role(user_id: str, payload: ChangeRoleRequest, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """Give someone another role or area. They are signed out, so their next sign-in shows the right screens."""
    require_role(user, {"admin"})
    target = _load_user(db, user_id)
    if target.user_id == user.user_id:
        raise HTTPException(status_code=422, detail="You can't change your own role; ask another admin")
    area = _check_role_and_area(db, payload.role, payload.assigned_cluster)
    if (payload.role, area) == (target.role, target.assigned_cluster):
        return _user_view(target)
    if target.role == "admin" and target.is_active and payload.role != "admin":
        _keep_one_admin(db, target)
    # Work already given out would be stuck: only this person can finish it, and only with access to its area.
    unfinished = db.execute(select(Batch.batch_id).where(
        Batch.assigned_user_id == target.user_id, Batch.work_status != "Completed")).scalars().all()
    if unfinished:
        raise HTTPException(status_code=409, detail=f"{target.full_name} still has {len(unfinished)} unfinished "
                                                    "batch(es). They must finish those first.")
    before = {"role": target.role, "assigned_cluster": target.assigned_cluster}
    target.role, target.assigned_cluster = payload.role, area
    revoke_sessions(db, target.user_id)
    audit(db, user.user_id, "USER_ROLE_CHANGED", "user", target.user_id, before=before,
          after={"role": target.role, "assigned_cluster": area})
    db.commit()
    return _user_view(target)


# --- Areas (admin only): so users can be given an area before the area list is imported ---


def _area_view(a: RegionArea) -> dict:
    return {"area_code": a.area_code, "macro_region": a.macro_region, "zone": a.zone, "woreda": a.woreda,
            "is_active": a.is_active}


@router.get("/admin/areas")
def list_areas(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, {"admin"})
    return [_area_view(a) for a in db.execute(select(RegionArea).order_by(RegionArea.area_code)).scalars()]


@router.post("/admin/areas")
def create_area(payload: CreateAreaRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, {"admin"})
    code = payload.area_code.upper()
    if db.execute(select(RegionArea).where(RegionArea.area_code == code)).scalar_one_or_none():
        raise HTTPException(status_code=409, detail=f"Area {code} already exists")
    area = RegionArea(area_code=code, macro_region=payload.macro_region.strip(), zone=payload.zone,
                      woreda=payload.woreda, is_active=True)
    db.add(area)
    audit(db, user.user_id, "AREA_CREATED", "region_area", code, after=_area_view(area))
    _commit_new(db, f"Area {code} already exists")
    return _area_view(area)


@router.post("/admin/areas/{area_code}/active")
def set_area_active(area_code: str, payload: SetActiveRequest, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    require_role(user, {"admin"})
    area = db.execute(select(RegionArea).where(RegionArea.area_code == area_code.upper())).scalar_one_or_none()
    if not area:
        raise HTTPException(status_code=404, detail="Area not found")
    before = area.is_active
    area.is_active = payload.is_active
    audit(db, user.user_id, "AREA_ACTIVATED" if payload.is_active else "AREA_DEACTIVATED", "region_area",
          area.area_code, before={"is_active": before}, after={"is_active": area.is_active})
    db.commit()
    return _area_view(area)
