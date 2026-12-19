"""Possible duplicate children and merging them (audit T3-8).

Two children in the same area are listed as possible duplicates when their names are nearly the same
(after case, spaces and punctuation are ignored) and their birth dates don't disagree. A person
looks at both and an admin merges: the duplicate's years, documents and bank account move to the
child kept; the duplicate's ID points to the kept child (like a transfer) and its status becomes
Merged. Nothing is merged automatically.
"""

import re
from difflib import SequenceMatcher

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from crms.db import AnnualRecord, BankAccount, Child, ChildCode, RegionArea, User
from crms.security import audit, get_current_user, get_db, has_region_access, require_role

router = APIRouter()
NAME_SIMILARITY = 0.88
HANDLED = {"annual_records", "bank_accounts", "child_codes"}  # moved by hand below; the rest by FK list


class MergeRequest(BaseModel):
    duplicate_id: str
    note: str = Field(min_length=5, max_length=500)


def _norm(name: str) -> str:
    return " ".join(re.sub(r"[^a-z ]", " ", (name or "").lower()).split())


@router.get("/duplicates")
def possible_duplicates(area_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, {"organizer", "admin"})
    if not has_region_access(db, user, area_code):
        raise HTTPException(status_code=404, detail="Area not found in your regions")
    kids = db.execute(
        select(Child).join(RegionArea, RegionArea.id == Child.area_id)
        .where(RegionArea.area_code == area_code, Child.status.is_distinct_from("Merged"))
        .order_by(Child.child_id)).scalars().all()
    names = [(_norm(k.full_name), k) for k in kids]
    pairs = []
    for i, (na, a) in enumerate(names):
        for nb, b in names[i + 1:]:
            if a.birth_date and b.birth_date and a.birth_date != b.birth_date:
                continue
            m = SequenceMatcher(None, na, nb)
            if m.real_quick_ratio() < NAME_SIMILARITY or m.quick_ratio() < NAME_SIMILARITY:
                continue
            score = m.ratio()
            if score >= NAME_SIMILARITY:
                pairs.append({"a": a.child_id, "b": b.child_id, "a_name": a.full_name, "b_name": b.full_name,
                              "birth_date": str(a.birth_date or b.birth_date or ""), "score": round(score, 2)})
    return sorted(pairs, key=lambda p: -p["score"])


@router.post("/children/{keep_id}/merge")
def merge(keep_id: str, body: MergeRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, {"admin"})
    dup_id = body.duplicate_id
    if dup_id == keep_id:
        raise HTTPException(status_code=422, detail="Choose two different children")
    found = {c.child_id: c for c in db.execute(
        select(Child).where(Child.child_id.in_(sorted([keep_id, dup_id]))).order_by(Child.child_id)
        .with_for_update()).scalars()}
    keep, dup = found.get(keep_id), found.get(dup_id)
    if not keep or not dup:
        raise HTTPException(status_code=404, detail="Child not found")
    if keep.area_id != dup.area_id:
        raise HTTPException(status_code=422, detail="Only children of the same area can be merged; transfer first")
    if "Merged" in (keep.status, dup.status):
        raise HTTPException(status_code=409, detail="One of them is already merged")

    years = lambda cid: set(db.execute(select(AnnualRecord.reporting_year)  # noqa: E731
                                       .where(AnnualRecord.child_id == cid)).scalars())
    both = sorted(years(keep_id) & years(dup_id))
    if both:
        raise HTTPException(status_code=409, detail=f"Both have a record for {both}; fix or remove one first")
    shared_batch = db.execute(text(
        "SELECT a.batch_id FROM batch_children a JOIN batch_children b ON a.batch_id = b.batch_id "
        "WHERE a.child_id = :k AND b.child_id = :d LIMIT 1"), {"k": keep_id, "d": dup_id}).scalar()
    if shared_batch:
        raise HTTPException(status_code=409, detail=f"Both are in batch {shared_batch}; finish that batch first")
    acc_keep, acc_dup = (db.execute(select(BankAccount).where(BankAccount.child_id == c)).scalar_one_or_none()
                         for c in (keep_id, dup_id))
    if acc_keep and acc_dup:
        if not acc_keep.current_number_hash or acc_keep.current_number_hash != acc_dup.current_number_hash:
            raise HTTPException(status_code=409, detail="Both have a different bank account; settle one first")
        acc_dup.status = "merged"  # the same account twice: the kept child's row stands, this one stays as history
    elif acc_dup:
        acc_dup.child_id = keep_id
    db.flush()

    before = {"duplicate": {"child_id": dup_id, "name": dup.full_name, "sex": dup.sex,
                            "birth_date": dup.birth_date, "status": dup.status}}
    db.execute(text("UPDATE annual_records SET child_id = :k WHERE child_id = :d"), {"k": keep_id, "d": dup_id})
    db.execute(text("UPDATE child_codes SET child_id = :k WHERE child_id = :d"), {"k": keep_id, "d": dup_id})
    # unmatched_photos only stores the ID as text (no foreign key), like in a transfer
    db.execute(text("UPDATE unmatched_photos SET matched_child_id = :k WHERE matched_child_id = :d"),
               {"k": keep_id, "d": dup_id})
    fks = db.execute(text(
        "SELECT c.conrelid::regclass::text, a.attname FROM pg_constraint c "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
        "WHERE c.contype = 'f' AND c.confrelid = 'public.children'::regclass")).all()
    moved = {}
    for table, column in fks:
        if table.removeprefix("public.") in HANDLED:
            continue
        n = db.execute(text(f'UPDATE {table} SET "{column}" = :k WHERE "{column}" = :d'),
                       {"k": keep_id, "d": dup_id}).rowcount
        if n:
            moved[f"{table}.{column}"] = n
    db.add(ChildCode(child_id=keep_id, old_code=dup_id, old_area_code=_area_code(db, dup.area_id),
                     reason=f"merged duplicate: {body.note.strip()}", changed_by=user.user_id))
    dup.status = "Merged"
    audit(db, user.user_id, "CHILD_MERGED", "child", keep_id, body.note.strip(), before=before,
          after={"kept": keep_id, "moved": moved})
    db.commit()
    return {"kept": keep_id, "merged": dup_id, "moved": moved}


def _area_code(db: Session, area_id: int) -> str:
    return db.execute(select(RegionArea.area_code).where(RegionArea.id == area_id)).scalar_one()
