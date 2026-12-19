"""Annual records (audit T3-1): one record per child per year, carried forward from the year before.

A record can be edited only while its year is within EDITABLE_YEARS_BACK of this year and it isn't
verified (an admin can reopen a verified year through the child-year state change). Every edit is
audited with the old and new values.
"""

import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from crms.config import EDITABLE_YEARS_BACK
from crms.db import AnnualRecord, User, utcnow
from crms.routes.children import _child_in_my_regions
from crms.schemas import AnnualRecordFields
from crms.security import audit, get_current_user, get_db, require_role

router = APIRouter()
EDITORS = {"employee", "organizer", "admin"}
FIELDS = list(AnnualRecordFields.model_fields)
LIMITS = {c.name: c.type.length for c in AnnualRecord.__table__.columns if getattr(c.type, "length", None)}


def _view(r: AnnualRecord) -> dict:
    return {"reporting_year": r.reporting_year, "data_status": r.data_status, "updated_at": r.updated_at,
            "editable": _editable(r), **{f: getattr(r, f) for f in FIELDS}}


def _editable(r: AnnualRecord) -> bool:
    return r.reporting_year >= date.today().year - EDITABLE_YEARS_BACK and r.data_status != "verified"


def _record(db: Session, child_id: str, year: int, lock: bool = False) -> AnnualRecord:
    q = select(AnnualRecord).where(AnnualRecord.child_id == child_id, AnnualRecord.reporting_year == year)
    rec = db.execute(q.with_for_update() if lock else q).scalar_one_or_none()
    if not rec:
        raise HTTPException(status_code=404, detail="No record for that child and year")
    return rec


@router.get("/children/{child_id}/years")
def list_years(child_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, EDITORS)
    _child_in_my_regions(db, user, child_id)
    recs = db.execute(select(AnnualRecord).where(AnnualRecord.child_id == child_id)
                      .order_by(AnnualRecord.reporting_year)).scalars()
    audit(db, user.user_id, "CHILD_YEARS_VIEWED", "child", child_id)
    db.commit()
    return [_view(r) for r in recs]


@router.post("/children/{child_id}/years/{year}")
def start_year(child_id: str, year: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Start a child's record for a year, copied from its latest earlier year (status 'imported')."""
    require_role(user, EDITORS)
    _child_in_my_regions(db, user, child_id, lock=True)  # the row lock serialises two starts
    if not date.today().year - EDITABLE_YEARS_BACK <= year <= date.today().year:
        raise HTTPException(status_code=422, detail="That year can't be started")
    if db.execute(select(AnnualRecord.annual_id).where(AnnualRecord.child_id == child_id,
                                                       AnnualRecord.reporting_year == year)).first():
        raise HTTPException(status_code=409, detail="That year already has a record")
    rec = carry_forward(db, user, child_id, year)
    db.commit()
    return _view(rec)


def carry_forward(db: Session, user: User, child_id: str, year: int) -> AnnualRecord:
    """New 'imported' record for the year, copied from the latest earlier year; the caller commits."""
    prev = db.execute(select(AnnualRecord).where(AnnualRecord.child_id == child_id, AnnualRecord.reporting_year < year)
                      .order_by(AnnualRecord.reporting_year.desc()).limit(1)).scalar_one_or_none()
    carried = {f: getattr(prev, f) for f in FIELDS} if prev else {}
    if prev and prev.child_age is not None:
        carried["child_age"] = prev.child_age + (year - prev.reporting_year)
    rec = AnnualRecord(annual_id=str(uuid.uuid4()), child_id=child_id, reporting_year=year,
                       data_status="imported", updated_at=utcnow(), **carried)
    db.add(rec)
    audit(db, user.user_id, "CHILD_YEAR_STARTED", "annual_record", rec.annual_id,
          f"{child_id} {year}" + (f", carried from {prev.reporting_year}" if prev else ""), after=carried)
    return rec


@router.patch("/children/{child_id}/years/{year}")
def edit_year(
    child_id: str,
    year: int,
    body: AnnualRecordFields,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, EDITORS)
    _child_in_my_regions(db, user, child_id)
    rec = _record(db, child_id, year, lock=True)
    if not _editable(rec):
        raise HTTPException(status_code=409, detail="This year is read-only (too old, or verified)")
    changes = body.model_dump(exclude_unset=True)
    for name, value in changes.items():
        if isinstance(value, str) and name in LIMITS and len(value) > LIMITS[name]:
            raise HTTPException(status_code=422, detail=f"{name} is longer than {LIMITS[name]} characters")
    before = {k: getattr(rec, k) for k in changes}
    for k, v in changes.items():
        setattr(rec, k, v)
    rec.updated_at = utcnow()
    audit(db, user.user_id, "CHILD_YEAR_EDITED", "annual_record", rec.annual_id, before=before, after=changes)
    db.commit()
    return _view(rec)
