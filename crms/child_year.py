"""Child-year states (audit T1-5): one table of allowed changes and who may make them.

A child-year is one annual_records row (one child, one reporting year).

  imported            row came from the Excel import, no documents checked yet
  documents_received  this year's photos/forms are in
  verified            a verifier accepted them
  failed              a verifier rejected them; a re-upload moves it back to documents_received

Change it here only; the database CHECK in migration 0003 lists the same states.
"""

from fastapi import HTTPException
from sqlalchemy.orm import Session

from crms.db import AnnualRecord, User, utcnow
from crms.security import audit

STATES = ("imported", "documents_received", "verified", "failed")
UPLOADERS = {"employee", "organizer", "admin"}
VERIFIERS = {"organizer", "admin"}

TRANSITIONS: dict[tuple[str, str], set[str]] = {
    ("imported", "documents_received"): UPLOADERS,
    ("documents_received", "verified"): VERIFIERS,
    ("documents_received", "failed"): VERIFIERS,
    ("failed", "documents_received"): UPLOADERS,  # re-upload
    ("verified", "documents_received"): {"admin"},  # reopen; a note is required
}
NOTE_REQUIRED = {("documents_received", "failed"), ("verified", "documents_received")}


def change_state(db: Session, user: User, record: AnnualRecord, to_state: str, note: str = "") -> None:
    """Check the change against TRANSITIONS and write the audit row in the same transaction."""
    from_state = record.data_status or "imported"
    allowed = TRANSITIONS.get((from_state, to_state))
    if allowed is None:
        raise HTTPException(status_code=409, detail=f"A child-year can't go from {from_state} to {to_state}")
    if user.role not in allowed:
        raise HTTPException(status_code=403, detail=f"Role {user.role} can't move a child-year to {to_state}")
    if (from_state, to_state) in NOTE_REQUIRED and not note.strip():
        raise HTTPException(status_code=422, detail="A note is required for this change")
    record.data_status = to_state
    record.updated_at = utcnow()
    audit(db, user.user_id, "CHILD_YEAR_STATE", "annual_record", record.annual_id, note,
          before={"data_status": from_state}, after={"data_status": to_state})
