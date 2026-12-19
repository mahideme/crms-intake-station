"""Confirming documents and batches, and distributing batches to employees."""

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import (
    select,
)
from sqlalchemy.orm import Session

from crms.child_year import change_state
from crms.config import ORGANIZED_DIR
from crms.db import AnnualRecord, Batch, BatchChild, Child, DocumentPhoto, Notification, RegionArea, User, utcnow
from crms.files import atomic_copy, path_inside, safe_component
from crms.routes.annual import carry_forward
from crms.routes.verification import PHOTO_TYPES
from crms.schemas import ConfirmBatchRequest, ConfirmDocumentRequest, DistributeBatchRequest
from crms.security import audit, get_current_user, get_db, has_region_access, require_role

router = APIRouter()

@router.post("/documents/{doc_id}/confirm")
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


def mark_documents_received(db: Session, user: User, confirmed: list[DocumentPhoto]) -> int:
    """Each child with a confirmed photo this batch: its year (started if missing) goes to documents_received.

    A year already further on (verified, failed, documents_received) is left alone; failed years
    take a new photo through the re-upload in the verification screen instead."""
    pairs = sorted({(d.child_id, d.reporting_year) for d in confirmed
                    if d.child_id and d.reporting_year and d.doc_type in PHOTO_TYPES})
    moved = 0
    for child_id, year in pairs:
        rec = db.execute(select(AnnualRecord).where(AnnualRecord.child_id == child_id,
                                                    AnnualRecord.reporting_year == year).with_for_update()
                         ).scalar_one_or_none()
        if rec is None:
            rec = carry_forward(db, user, child_id, year)
        if (rec.data_status or "imported") == "imported":
            change_state(db, user, rec, "documents_received", "photos confirmed in batch")
            moved += 1
    return moved


@router.post("/batches/{batch_id}/confirm")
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

    photos_in = mark_documents_received(db, user, confirmed)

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
        f"confirmed_docs={len(confirmed)} left_unconfirmed={len(unconfirmed)} child_years_ready={photos_in}",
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


@router.post("/batches/{batch_id}/distribute")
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
