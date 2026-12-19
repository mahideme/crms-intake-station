"""Audit entries carry before/after values, and child record reads are logged (audit T2-3)."""

import json

from fastapi.testclient import TestClient
from sqlalchemy import select

import main
from factories import add_area, add_batch, add_doc, add_user, login_headers


def _entries(action):
    with main.SessionLocal() as db:
        rows = db.execute(select(main.AuditLog).where(main.AuditLog.action == action)).scalars().all()
        return [json.loads(r.details_json) if r.details_json else {} for r in rows]


def test_doc_confirm_records_before_and_after(fresh_db):
    with main.SessionLocal() as db:
        aby = add_area(db, "ABY")
        db.add_all([main.Child(child_id=c, area_id=aby.id, full_name=c) for c in ("ABY0001", "ABY0002")])
        add_user(db, "org", "organizer", "ABY")
        doc = add_doc(db, add_batch(db, "ABY"), "ABY0001")
        h, doc_id = login_headers(db, "org"), doc.doc_id
        db.commit()
    c = TestClient(main.app)
    assert c.post(f"/documents/{doc_id}/confirm", headers=h, json={"child_id": "ABY0002"}).status_code == 200
    [entry] = _entries("DOC_CONFIRMED")
    assert entry["before"] == {"child_id": "ABY0001", "match_status": "suggested"}
    assert entry["after"] == {"child_id": "ABY0002", "match_status": "confirmed"}

    assert c.get("/children/ABY0002", headers=h).status_code == 200
    assert len(_entries("CHILD_VIEWED")) == 1
