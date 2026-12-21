"""Child lookup, the employee work queue, and previews."""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import (
    select,
)
from sqlalchemy.orm import Session

from crms.db import Batch, BatchChild, Child, DocumentPhoto, RegionArea, User, utcnow
from crms.files import build_preview
from crms.schemas import FinishChildRequest
from crms.security import audit, get_current_user, get_db, has_region_access, require_role

router = APIRouter()

@router.get("/children/{child_id}")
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

@router.get("/employee/batches/{batch_id}/next-child")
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


@router.post("/employee/batch-children/{batch_child_id}/finish")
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
    db.flush()
    still_pending = db.execute(
        select(BatchChild).where(BatchChild.batch_id == batch.batch_id, BatchChild.work_state == "Pending")
    ).first()
    if still_pending is None:  # the last child: the batch is finished
        batch.work_status = "Completed"
        batch.completed_at = utcnow()
        batch.completed_by = user.user_id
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


@router.get("/files/{doc_id}/preview")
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
