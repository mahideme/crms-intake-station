"""Draft batches, document upload and matching of unmatched photos."""

import hashlib
import os
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError
from sqlalchemy import (
    select,
)
from sqlalchemy.orm import Session

from crms.config import ALLOWED_EXTENSIONS, MAX_UPLOAD_BYTES, ORIGINALS_DIR, STAGING_DIR
from crms.db import Batch, DocumentPhoto, RegionArea, UnmatchedPhoto, User
from crms.files import safe_component
from crms.routes.children import current_child
from crms.schemas import CreateBatchRequest, DocType, MatchUnmatchedRequest
from crms.security import audit, get_current_user, get_db, has_region_access, require_role

router = APIRouter()

def propose_child_from_filename(db: Session, filename: str, area_code: str) -> Optional[str]:
    stem = Path(filename).stem
    candidates = [part.strip() for part in stem.replace("-", "_").split("_") if part.strip()]
    area = db.execute(select(RegionArea).where(RegionArea.area_code == area_code)).scalar_one_or_none()
    if not area:
        return None
    for token in candidates:
        child = current_child(db, token)  # follows a merge; never a Merged child
        if child and child.area_id == area.id:
            return child.child_id
    return None

@router.post("/batches")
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


@router.post("/batches/{batch_id}/documents")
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

    if idempotency_key and len(idempotency_key) > 100:
        raise HTTPException(status_code=422, detail="Idempotency-Key is longer than 100 characters")
    if idempotency_key:
        existing = db.execute(
            select(DocumentPhoto).where(DocumentPhoto.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if existing and existing.batch_id != batch.batch_id:
            raise HTTPException(status_code=409, detail="This Idempotency-Key was already used for another batch")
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
            try:
                with Image.open(staged_file) as im:
                    im.verify()
            except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
                raise HTTPException(status_code=422, detail="This file is not a readable image") from exc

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


@router.post("/unmatched-photos/{photo_id}/match")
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

    child = current_child(db, payload.child_id)  # an old or merged ID leads to the child as it is now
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
