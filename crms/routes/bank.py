"""Bank verification (audit T3-4).

- Numbers are stored encrypted (crms/bank_crypto.py); screens see only the last 4 digits.
- Maker-checker: one person proposes a number (new, corrected, or re-typed to confirm an imported
  one), a different person approves or rejects it. Only an approved number becomes current.
- An account number used by several children is shown, not blocked: siblings often share the
  guardian's account.
- An admin can see a full number by giving a reason; every look is audited.
"""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from crms import bank_crypto
from crms.db import BankAccount, Child, RegionArea, User, utcnow
from crms.routes.children import _child_in_my_regions
from crms.schemas import BankCheck, BankProposal, BankReveal
from crms.security import audit, get_current_user, get_db, has_region_access, require_role

router = APIRouter()
BANK_ROLES = {"organizer", "admin"}
QUEUE_STATES = {"pending_check", "needs_check", "imported", "change_rejected", "verified"}


def _key() -> bytes:
    try:
        return bank_crypto.load_key()
    except bank_crypto.BankKeyMissing as exc:
        raise HTTPException(status_code=503, detail=f"Bank checks are off: {exc}") from exc


def _account(db: Session, child_id: str, lock: bool = False) -> Optional[BankAccount]:
    q = select(BankAccount).where(BankAccount.child_id == child_id)
    return db.execute(q.with_for_update() if lock else q).scalar_one_or_none()


def _shared_with(db: Session, user: User, acc: BankAccount) -> list[str]:
    """Other children paid into the same account, limited to areas the user may see."""
    if not acc.current_number_hash:
        return []
    rows = db.execute(
        select(BankAccount.child_id, RegionArea.area_code)
        .join(Child, Child.child_id == BankAccount.child_id)
        .join(RegionArea, RegionArea.id == Child.area_id)
        .where(BankAccount.current_number_hash == acc.current_number_hash, BankAccount.child_id != acc.child_id)
        .order_by(BankAccount.child_id)).all()
    return [c for c, area in rows if has_region_access(db, user, area)]


def _view(db: Session, user: User, child: Child, acc: Optional[BankAccount]) -> dict:
    if not acc:
        return {"child_id": child.child_id, "status": None, "beneficiary_name": child.full_name}
    maker = db.get(User, acc.proposed_by) if acc.proposed_by else None
    return {
        "child_id": acc.child_id, "beneficiary_name": acc.beneficiary_name, "status": acc.status,
        "holder": acc.current_holder, "branch": acc.current_branch,
        "number": bank_crypto.masked(acc.current_last4),
        "proposed": None if not acc.proposed_last4 else {
            "holder": acc.proposed_holder, "branch": acc.proposed_branch,
            "number": bank_crypto.masked(acc.proposed_last4), "by": acc.proposed_by,
            "by_name": maker.full_name if maker else None, "at": acc.proposed_at},
        "last_check": None if not acc.checked_by else {
            "by": acc.checked_by, "at": acc.checked_at, "note": acc.check_note},
        "shared_with": _shared_with(db, user, acc),
    }


@router.get("/bank/{child_id}")
def get_bank(child_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, BANK_ROLES)
    child, _ = _child_in_my_regions(db, user, child_id)
    return _view(db, user, child, _account(db, child_id))


@router.post("/bank/{child_id}/proposal")
def propose(child_id: str, body: BankProposal, user: User = Depends(get_current_user),
            db: Session = Depends(get_db)):
    """Maker step: the number waits as pending_check until someone else approves it."""
    require_role(user, BANK_ROLES)
    key = _key()
    child, _ = _child_in_my_regions(db, user, child_id, lock=True)
    try:
        number = bank_crypto.clean_number(body.number)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    acc = _account(db, child_id, lock=True)
    if not acc:
        acc = BankAccount(account_id=str(uuid.uuid4()), child_id=child_id, beneficiary_name=child.full_name[:150])
        db.add(acc)
    before = {"status": acc.status, "proposed_last4": acc.proposed_last4}
    acc.proposed_number_enc, acc.proposed_last4, _ = bank_crypto.sealed(key, number)
    acc.proposed_holder, acc.proposed_branch = body.holder.strip(), body.branch.strip() or None
    acc.proposed_by, acc.proposed_at = user.user_id, utcnow()
    acc.status, acc.updated_at = "pending_check", utcnow()
    audit(db, user.user_id, "BANK_CHANGE_PROPOSED", "bank_account", child_id, before=before,
          after={"status": acc.status, "proposed_last4": acc.proposed_last4, "holder": acc.proposed_holder})
    db.commit()
    return _view(db, user, child, acc)


@router.post("/bank/{child_id}/check")
def check(child_id: str, body: BankCheck, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Checker step: the checker types the number from the bank book; approve only if it matches the proposal.

    Reject drops the proposal (a note is required)."""
    require_role(user, BANK_ROLES)
    key = _key()
    child, _ = _child_in_my_regions(db, user, child_id, lock=True)
    acc = _account(db, child_id, lock=True)
    if not acc or acc.status != "pending_check" or acc.proposed_number_enc is None:
        raise HTTPException(status_code=409, detail="No proposed change waits for a check")
    if acc.proposed_by == user.user_id:
        raise HTTPException(status_code=403, detail="The person who proposed a change can't check it")
    if acc.proposed_at != body.proposed_at:
        raise HTTPException(status_code=409, detail="The proposal changed since you opened it; reload it first")
    if not body.approve and not body.note.strip():
        raise HTTPException(status_code=422, detail="Say why the change is rejected")
    before = {"status": acc.status, "last4": acc.current_last4, "holder": acc.current_holder}
    if body.approve:
        number = bank_crypto.decrypt(key, acc.proposed_number_enc)
        try:
            typed = bank_crypto.clean_number(body.number)
        except ValueError:
            typed = ""
        if typed != number:
            raise HTTPException(status_code=422, detail="The number you typed doesn't match the proposal")
        acc.current_number_enc, acc.current_last4, acc.current_number_hash = bank_crypto.sealed(key, number)
        acc.current_holder, acc.current_branch = acc.proposed_holder, acc.proposed_branch
        acc.status = "verified"
    else:
        acc.status = "change_rejected"
    acc.proposed_number_enc = acc.proposed_last4 = acc.proposed_holder = acc.proposed_branch = None
    acc.checked_by, acc.checked_at, acc.check_note = user.user_id, utcnow(), body.note.strip() or None
    acc.updated_at = utcnow()
    audit(db, user.user_id, "BANK_CHANGE_APPROVED" if body.approve else "BANK_CHANGE_REJECTED", "bank_account",
          child_id, details=body.note.strip(), before=before,
          after={"status": acc.status, "last4": acc.current_last4, "holder": acc.current_holder})
    db.commit()
    return _view(db, user, child, acc)


@router.post("/bank/{child_id}/reveal")
def reveal(child_id: str, body: BankReveal, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Full current number, admin only, with the reason kept in the audit log."""
    require_role(user, {"admin"})
    key = _key()
    _child_in_my_regions(db, user, child_id)
    acc = _account(db, child_id)
    if not acc or acc.current_number_enc is None:
        raise HTTPException(status_code=404, detail="No encrypted number on file")
    audit(db, user.user_id, "BANK_NUMBER_REVEALED", "bank_account", child_id, details=body.reason.strip())
    db.commit()
    return {"child_id": child_id, "number": bank_crypto.decrypt(key, acc.current_number_enc)}


@router.get("/bank-queue")
def bank_queue(area_code: str, status: str = "pending_check", user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """Accounts of one area in one status, with how many other children share each account."""
    require_role(user, BANK_ROLES)
    if status not in QUEUE_STATES:
        raise HTTPException(status_code=422, detail=f"status is one of {', '.join(sorted(QUEUE_STATES))}")
    if not has_region_access(db, user, area_code):
        raise HTTPException(status_code=404, detail="Area not found in your regions")
    sharing = (select(BankAccount.current_number_hash.label("h"), func.count().label("n"))
               .where(BankAccount.current_number_hash.is_not(None))
               .group_by(BankAccount.current_number_hash).subquery())
    rows = db.execute(
        select(BankAccount, sharing.c.n)
        .join(Child, Child.child_id == BankAccount.child_id)
        .join(RegionArea, RegionArea.id == Child.area_id)
        .outerjoin(sharing, sharing.c.h == BankAccount.current_number_hash)
        .where(RegionArea.area_code == area_code, BankAccount.status == status)
        .order_by(BankAccount.child_id)).all()
    return [{"child_id": a.child_id, "beneficiary_name": a.beneficiary_name, "status": a.status,
             "holder": a.current_holder, "number": bank_crypto.masked(a.current_last4),
             "proposed_number": bank_crypto.masked(a.proposed_last4), "proposed_by": a.proposed_by,
             "shared_by": (n or 1) - 1} for a, n in rows]
