"""Photo verification (audit T3-2) and the failed queue with re-upload (T3-3).

A verifier compares this year's photo with last year's and with the first photo on file (3-way);
a first-year child has no earlier photo, so the comparison is 2-way. The verifier records one of
four outcomes; MATCH moves the child-year to verified, the others to failed. A failed child-year
gets a new photo revision by re-upload (the old revision is kept) and is ready to verify again.
No face recognition: a person decides every time.
"""

import hashlib
import os
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from crms import photo_quality
from crms.child_year import UPLOADERS, VERIFIERS, change_state
from crms.config import ALLOWED_EXTENSIONS, MAX_UPLOAD_BYTES, ORIGINALS_DIR, STAGING_DIR
from crms.db import AnnualRecord, Child, DocumentPhoto, PhotoVerification, RegionArea, User, utcnow
from crms.files import safe_component
from crms.routes.children import _child_in_my_regions
from crms.schemas import VerificationOutcome, VerifyRequest
from crms.security import audit, get_current_user, get_db, has_region_access, require_role

router = APIRouter()
# The face photo is child_photo (intake_sync's portrait). photo_verification is the photo of the code
# card, also used for late-matched photos; it is shown only when a year has no child_photo.
PHOTO_TYPES = ("child_photo", "photo_verification")


def _usable(child_id: str):
    return ((DocumentPhoto.child_id == child_id) & DocumentPhoto.doc_type.in_(PHOTO_TYPES)
            & DocumentPhoto.is_active_revision.is_(True) & (DocumentPhoto.match_status == "confirmed"))


def _photo(db: Session, child_id: str, where) -> Optional[DocumentPhoto]:
    return db.execute(
        select(DocumentPhoto)
        .where(_usable(child_id), where)
        .order_by(DocumentPhoto.reporting_year.desc(), (DocumentPhoto.doc_type == "child_photo").desc(),
                  DocumentPhoto.uploaded_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def _photos(db: Session, child_id: str, year: int) -> dict:
    current = _photo(db, child_id, DocumentPhoto.reporting_year == year)
    previous = _photo(db, child_id, DocumentPhoto.reporting_year < year)
    first_year = db.execute(
        select(func.min(DocumentPhoto.reporting_year)).where(_usable(child_id), DocumentPhoto.reporting_year < year)
    ).scalar()
    first = _photo(db, child_id, DocumentPhoto.reporting_year == first_year) if first_year else None
    if first and previous and first.doc_id == previous.doc_id:
        first = None  # only one earlier photo: show it once
    return {"current": current, "previous": previous, "first": first}


def _doc_view(d: Optional[DocumentPhoto]) -> Optional[dict]:
    if not d:
        return None
    return {"doc_id": d.doc_id, "doc_type": d.doc_type, "reporting_year": d.reporting_year,
            "revision": d.revision_number, "quality": photo_quality.check(Path(d.storage_path)),
            "preview_url": f"/files/{d.doc_id}/preview?size=1024"}


def _year(db: Session, child_id: str, year: int, lock: bool = False) -> AnnualRecord:
    q = select(AnnualRecord).where(AnnualRecord.child_id == child_id, AnnualRecord.reporting_year == year)
    rec = db.execute(q.with_for_update() if lock else q).scalar_one_or_none()
    if not rec:
        raise HTTPException(status_code=404, detail="No record for that child and year")
    return rec


@router.get("/verification/{child_id}/{year}")
def get_comparison(child_id: str, year: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The photos to compare side by side, and earlier decisions for this child-year."""
    require_role(user, VERIFIERS)
    _child_in_my_regions(db, user, child_id)
    rec = _year(db, child_id, year)
    p = _photos(db, child_id, year)
    history = db.execute(select(PhotoVerification).where(PhotoVerification.annual_id == rec.annual_id)
                         .order_by(PhotoVerification.verified_at)).scalars()
    return {
        "child_id": child_id, "reporting_year": year, "data_status": rec.data_status,
        "mode": "3-way" if p["first"] else ("2-way" if p["previous"] else "first year"),
        "current": _doc_view(p["current"]), "previous": _doc_view(p["previous"]), "first": _doc_view(p["first"]),
        "decisions": [{"outcome": v.status, "note": v.remarks, "by": v.verified_by, "at": v.verified_at,
                       "photo_id": v.current_photo_id} for v in history],
    }


@router.post("/verification/{child_id}/{year}")
def record_decision(
    child_id: str,
    year: int,
    body: VerifyRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, VERIFIERS)
    _child_in_my_regions(db, user, child_id)
    rec = _year(db, child_id, year, lock=True)
    p = _photos(db, child_id, year)
    if not p["current"]:
        raise HTTPException(status_code=409, detail="There is no photo for this year to verify")
    if body.photo_id != p["current"].doc_id:
        raise HTTPException(status_code=409, detail="A newer photo came in for this child-year; reload it first")
    passed = body.outcome == VerificationOutcome.MATCH
    if not passed and not body.note.strip():
        raise HTTPException(status_code=422, detail="Say what is wrong in the note")
    change_state(db, user, rec, "verified" if passed else "failed", body.note)  # 409 unless documents_received
    reference = p["previous"] or p["first"]
    db.add(PhotoVerification(
        verification_id=str(uuid.uuid4()), annual_id=rec.annual_id, current_photo_id=p["current"].doc_id,
        reference_photo_id=reference.doc_id if reference else None, status=body.outcome.value,
        failure_reason=None if passed else body.outcome.value, remarks=body.note.strip() or None,
        verified_by=user.user_id, verified_at=utcnow()))
    db.commit()
    return {"child_id": child_id, "reporting_year": year, "outcome": body.outcome.value,
            "data_status": rec.data_status}


@router.get("/verification-queue")
def queue(
    area_code: str,
    year: int,
    state: str = "to_verify",
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Child-years of one area and year.

    to_verify: photos are in and waiting for a verifier (re-uploads carry the "Ready for re-verification" badge)
    failed:    a verifier rejected the photo; a new one is needed
    """
    require_role(user, UPLOADERS)
    if state not in {"to_verify", "failed"}:
        raise HTTPException(status_code=422, detail="state is to_verify or failed")
    if not has_region_access(db, user, area_code):
        raise HTTPException(status_code=404, detail="Area not found in your regions")
    last = (select(PhotoVerification.annual_id, func.max(PhotoVerification.verified_at).label("at"))
            .group_by(PhotoVerification.annual_id).subquery())
    rows = db.execute(
        select(AnnualRecord, PhotoVerification)
        .join(Child, Child.child_id == AnnualRecord.child_id)
        .join(RegionArea, RegionArea.id == Child.area_id)
        .outerjoin(last, last.c.annual_id == AnnualRecord.annual_id)
        .outerjoin(PhotoVerification, (PhotoVerification.annual_id == last.c.annual_id)
                   & (PhotoVerification.verified_at == last.c.at))
        .where(RegionArea.area_code == area_code, AnnualRecord.reporting_year == year,
               AnnualRecord.data_status == ("failed" if state == "failed" else "documents_received"))
        .order_by(AnnualRecord.child_id)
    ).all()
    return [{"child_id": r.child_id, "reporting_year": r.reporting_year,
             "last_outcome": v.status if v else None, "last_note": v.remarks if v else None,
             "verified_at": v.verified_at if v else None,
             "badge": "Ready for re-verification" if v and state == "to_verify" else None} for r, v in rows]


@router.post("/verification/{child_id}/{year}/photo")
async def reupload_photo(
    child_id: str,
    year: int,
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """New photo revision for a failed child-year; the old revision stays on file, inactive."""
    require_role(user, UPLOADERS)
    _child_in_my_regions(db, user, child_id)
    rec = _year(db, child_id, year, lock=True)
    if rec.data_status != "failed":
        raise HTTPException(status_code=409, detail="Only a failed child-year takes a new photo here")
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS or ext == ".pdf":
        raise HTTPException(status_code=422, detail="Unsupported file type")
    staged = STAGING_DIR / f"{uuid.uuid4()}{ext}"
    final: Optional[Path] = None
    hasher, total = hashlib.sha256(), 0
    try:
        with staged.open("wb") as out:
            while chunk := await file.read(1024 * 256):
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=422, detail="File exceeds size limit")
                hasher.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        with Image.open(staged) as im:
            im.verify()
        final = ORIGINALS_DIR / f"{uuid.uuid4()}{ext}"
        os.replace(staged, final)
        # replaces this year's face photo; a code-card photo (photo_verification) stays on file
        old = _photo(db, child_id, (DocumentPhoto.reporting_year == year) & (DocumentPhoto.doc_type == "child_photo"))
        revision = 1
        if old:
            old.is_active_revision = False
            revision = (old.revision_number or 1) + 1
        doc_id = str(uuid.uuid4())
        db.add(DocumentPhoto(
            doc_id=doc_id, child_id=child_id, reporting_year=year,
            doc_type="child_photo", original_filename=file.filename or "unknown",
            standardized_filename=f"{safe_component(child_id, 'child ID')}_{year}_photo_r{revision}_{doc_id[:8]}{ext}",
            storage_path=str(final), revision_number=revision, is_active_revision=True,
            batch_id=old.batch_id if old else None, match_status="confirmed", sha256_hash=hasher.hexdigest()))
        audit(db, user.user_id, "PHOTO_REUPLOADED", "document_photo", doc_id,
              before={"doc_id": old.doc_id if old else None}, after={"revision": revision})
        change_state(db, user, rec, "documents_received")
        db.commit()
        return {"doc_id": doc_id, "revision": revision, "data_status": rec.data_status,
                "quality": photo_quality.check(final)}
    except BaseException:
        db.rollback()
        staged.unlink(missing_ok=True)
        if final is not None:
            final.unlink(missing_ok=True)
        raise
