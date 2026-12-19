"""Child transfers with code history (audit T1-4) and child-year state changes (T1-5)."""

import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from crms.child_year import change_state
from crms.db import AnnualRecord, Child, ChildCode, RegionArea, UnmatchedPhoto, User
from crms.schemas import ChildYearStateRequest, TransferChildRequest
from crms.security import audit, get_current_user, get_db, has_region_access, require_role

router = APIRouter()


def _child_in_my_regions(db: Session, user: User, child_id: str, lock: bool = False) -> tuple[Child, RegionArea]:
    q = select(Child).where(Child.child_id == child_id)
    child = db.execute(q.with_for_update() if lock else q).scalar_one_or_none()
    area = db.get(RegionArea, child.area_id) if child else None
    if not child or not area or not has_region_access(db, user, area.area_code):
        raise HTTPException(status_code=404, detail="Child not found in your regions")
    return child, area


def current_child(db: Session, child_id: str) -> Optional[Child]:
    """The child an ID stands for today: itself, or where child_codes sends it (transfer, merge).

    A Merged child is never returned; its ID leads to the child it was merged into."""
    child = db.get(Child, child_id)
    if child is None or child.status == "Merged":
        moved = db.execute(select(ChildCode.child_id).where(ChildCode.old_code == child_id)).scalar_one_or_none()
        child = db.get(Child, moved) if moved else None
    return child if child is not None and child.status != "Merged" else None


def next_code(db: Session, area_code: str) -> str:
    """Next free number for the area, never reusing a code a transferred child once had.

    Keeps the area's existing width (ABY0001 -> ABY0002, ABY7 -> ABY8)."""
    highest, width = db.execute(
        text(
            "SELECT max(substring(c FROM :start)::int), max(length(c)) - :prefix_len FROM ("
            " SELECT child_id AS c FROM children WHERE child_id ~ :pat"
            " UNION ALL SELECT old_code FROM child_codes WHERE old_code ~ :pat) x"
        ),
        {"start": len(area_code) + 1, "prefix_len": len(area_code), "pat": f"^{re.escape(area_code)}[0-9]+$"},
    ).one()
    return f"{area_code}{(highest or 0) + 1:0{width or 1}d}"


@router.post("/children/{child_id}/transfer")
def transfer_child(
    child_id: str,
    body: TransferChildRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Move a child to another area: new visible Child ID, every record follows, old ID kept."""
    require_role(user, {"admin"})
    if not body.reason.strip():
        raise HTTPException(status_code=422, detail="A reason is required")
    child, old_area = _child_in_my_regions(db, user, child_id, lock=True)
    if child.status == "Merged":
        raise HTTPException(status_code=409, detail="This child was merged into another; transfer that one")
    new_area = db.execute(
        select(RegionArea).where(RegionArea.area_code == body.to_area_code, RegionArea.is_active.is_(True))
    ).scalar_one_or_none()
    if not new_area:
        raise HTTPException(status_code=422, detail="Unknown or inactive area")
    if new_area.id == child.area_id:
        raise HTTPException(status_code=409, detail="The child is already in that area")
    # One transfer at a time per target area, so two can't take the same new number.
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"child_code:{new_area.area_code}"})
    new_id = next_code(db, new_area.area_code)
    db.add(ChildCode(child_id=child_id, old_code=child_id, old_area_code=old_area.area_code,
                     reason=body.reason.strip(), changed_by=user.user_id))
    db.flush()
    # Foreign keys cascade (migration 0003); unmatched_photos only stores the ID as text.
    db.execute(update(Child).where(Child.child_id == child_id).values(child_id=new_id, area_id=new_area.id))
    db.execute(update(UnmatchedPhoto).where(UnmatchedPhoto.matched_child_id == child_id)
               .values(matched_child_id=new_id))
    audit(db, user.user_id, "CHILD_TRANSFERRED", "child", new_id, body.reason.strip(),
          before={"child_id": child_id, "area_code": old_area.area_code},
          after={"child_id": new_id, "area_code": new_area.area_code})
    db.commit()
    db.expire_all()
    return {"child_id": new_id, "old_child_id": child_id, "area_code": new_area.area_code}


@router.get("/children/{code}/history")
def child_code_history(code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Find a child by its current or any earlier Child ID, with every earlier ID."""
    require_role(user, {"organizer", "employee", "admin"})
    old = db.execute(select(ChildCode).where(ChildCode.old_code == code)).scalar_one_or_none()
    child, area = _child_in_my_regions(db, user, old.child_id if old else code)
    codes = db.execute(
        select(ChildCode).where(ChildCode.child_id == child.child_id).order_by(ChildCode.retired_at)
    ).scalars()
    return {
        "child_id": child.child_id,
        "area_code": area.area_code,
        "earlier_ids": [
            {"child_id": c.old_code, "area_code": c.old_area_code, "until": c.retired_at, "reason": c.reason}
            for c in codes
        ],
    }


@router.post("/children/{child_id}/years/{year}/state")
def change_child_year_state(
    child_id: str,
    year: int,
    body: ChildYearStateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _child_in_my_regions(db, user, child_id)
    record = db.execute(
        select(AnnualRecord)
        .where(AnnualRecord.child_id == child_id, AnnualRecord.reporting_year == year)
        .with_for_update()
    ).scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="No record for that child and year")
    change_state(db, user, record, body.to_state, body.note)
    db.commit()
    return {"child_id": child_id, "reporting_year": year, "data_status": record.data_status}
