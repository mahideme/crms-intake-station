"""Lists the desktop needs to move a batch along: batches of an area, the employees who can take one,
and an employee's own batches. Read-only; the changes go through review.py and employee.py."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from crms.db import Batch, BatchChild, DocumentPhoto, RegionArea, RegionCoverage, User
from crms.security import get_current_user, get_db, has_region_access, require_role

router = APIRouter()


def _progress(db: Session, batch_ids: list[str]) -> dict[str, dict[str, int]]:
    """Per batch: confirmed / unconfirmed documents and children Pending / Done / Failed."""
    out: dict[str, dict[str, int]] = {b: {"docs_confirmed": 0, "docs_unconfirmed": 0, "children_pending": 0,
                                          "children_done": 0, "children_failed": 0} for b in batch_ids}
    if not batch_ids:
        return out
    for batch_id, status, n in db.execute(
        select(DocumentPhoto.batch_id, DocumentPhoto.match_status, func.count())
        .where(DocumentPhoto.batch_id.in_(batch_ids))
        .group_by(DocumentPhoto.batch_id, DocumentPhoto.match_status)
    ):
        key = "docs_confirmed" if status == "confirmed" else "docs_unconfirmed"
        out[batch_id][key] += n
    for batch_id, state, n in db.execute(
        select(BatchChild.batch_id, BatchChild.work_state, func.count())
        .where(BatchChild.batch_id.in_(batch_ids))
        .group_by(BatchChild.batch_id, BatchChild.work_state)
    ):
        key = {"Pending": "children_pending", "Done": "children_done", "Failed": "children_failed"}.get(state)
        if key:
            out[batch_id][key] += n
    return out


def _rows(db: Session, batches: list[Batch]) -> list[dict]:
    names = dict(db.execute(select(User.user_id, User.full_name)).all())
    progress = _progress(db, [b.batch_id for b in batches])
    return [
        {
            "batch_id": b.batch_id,
            "area_code": b.area_code,
            "reporting_year": b.reporting_year,
            "stage": b.stage,
            "work_status": b.work_status,
            "assigned_user_id": b.assigned_user_id,
            "assigned_to": names.get(b.assigned_user_id) if b.assigned_user_id else None,
            "created_at": b.created_at,
            **progress[b.batch_id],
        }
        for b in batches
    ]


@router.get("/batches")
def list_batches(
    area_code: str,
    year: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Batches of one area, newest first, with how far each has got."""
    require_role(user, {"organizer", "admin"})
    area_code = area_code.strip().upper()
    if not has_region_access(db, user, area_code):
        raise HTTPException(status_code=403, detail="Region access denied")
    q = select(Batch).where(Batch.area_code == area_code)
    if year is not None:
        q = q.where(Batch.reporting_year == year)
    batches = db.execute(q.order_by(Batch.created_at.desc()).limit(200)).scalars().all()
    return _rows(db, list(batches))


@router.get("/area-employees")
def area_employees(
    area_code: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Active employees who can work on this area: home area, or covering it today."""
    require_role(user, {"organizer", "admin"})
    area_code = area_code.strip().upper()
    if not has_region_access(db, user, area_code):
        raise HTTPException(status_code=403, detail="Region access denied")
    if not db.execute(select(RegionArea).where(RegionArea.area_code == area_code)).first():
        raise HTTPException(status_code=404, detail="Unknown area code")
    candidates = db.execute(
        select(User).where(User.role == "employee", User.is_active.is_(True)).order_by(User.full_name)
    ).scalars().all()
    covering = {u for (u,) in db.execute(select(RegionCoverage.user_id).where(RegionCoverage.area_code == area_code))}
    return [
        {"user_id": u.user_id, "username": u.username, "full_name": u.full_name}
        for u in candidates
        if (u.assigned_cluster == area_code or u.user_id in covering) and has_region_access(db, u, area_code)
    ]


@router.get("/employee/batches")
def my_batches(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The batches handed to this employee that still have work, oldest first."""
    require_role(user, {"employee"})
    batches = db.execute(
        select(Batch)
        .where(Batch.assigned_user_id == user.user_id, Batch.stage == "Distributed")
        .order_by(Batch.distributed_at.asc())
    ).scalars().all()
    return [r for r in _rows(db, list(batches)) if r["work_status"] != "Completed"]
