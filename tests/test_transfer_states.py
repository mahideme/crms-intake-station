"""T1-4 transfers keep history; T1-5 child-year state changes follow one table."""

import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import main
from conftest import TEST_DB_URL, libpq_url
from factories import add_area, add_batch, add_doc, add_user, login_headers


@pytest.fixture
def world(fresh_db):
    with main.SessionLocal() as db:
        aaa, bbb = add_area(db, "AAA"), add_area(db, "BBB")
        db.add_all([main.Child(child_id="AAA0001", area_id=aaa.id, full_name="Moving child"),
                    main.Child(child_id="BBB0001", area_id=bbb.id, full_name="Other child")])
        db.flush()
        db.add(main.AnnualRecord(annual_id=str(uuid.uuid4()), child_id="AAA0001", reporting_year=2026,
                                 data_status="imported"))
        add_doc(db, add_batch(db, "AAA"), "AAA0001")
        db.add(main.UnmatchedPhoto(id=str(uuid.uuid4()), original_filename="p.jpg", storage_path="x",
                                   area_code="AAA", reporting_year=2026, matched_child_id="AAA0001"))
        users = {r: add_user(db, f"u-{r}", r, "AAA") for r in ("admin", "organizer", "employee")}
        h = {r: login_headers(db, u.user_id) for r, u in users.items()}
        db.commit()
    yield {"c": TestClient(main.app), "h": h}


def test_transfer_moves_every_record_and_keeps_the_old_id(world):
    c, h = world["c"], world["h"]
    r = c.post("/children/AAA0001/transfer", json={"to_area_code": "BBB", "reason": "family moved"},
               headers=h["admin"])
    assert r.status_code == 200, r.text
    assert r.json() == {"child_id": "BBB0002", "old_child_id": "AAA0001", "area_code": "BBB"}
    with main.SessionLocal() as db:
        for model in (main.AnnualRecord, main.DocumentPhoto):
            assert db.execute(select(model.child_id)).scalars().all() == ["BBB0002"]
        assert db.execute(select(main.UnmatchedPhoto.matched_child_id)).scalar() == "BBB0002"
        assert db.get(main.Child, "AAA0001") is None
        audit = db.execute(select(main.AuditLog).where(main.AuditLog.action == "CHILD_TRANSFERRED")).scalar_one()
        assert audit.details_json["before"]["child_id"] == "AAA0001"
    hist = c.get("/children/AAA0001/history", headers=h["admin"]).json()
    assert hist["child_id"] == "BBB0002" and hist["earlier_ids"][0]["child_id"] == "AAA0001"


def test_a_retired_id_is_never_given_out_again(world):
    c, h = world["c"], world["h"]
    c.post("/children/AAA0001/transfer", json={"to_area_code": "BBB", "reason": "moved"}, headers=h["admin"])
    back = c.post("/children/BBB0002/transfer", json={"to_area_code": "AAA", "reason": "moved back"},
                  headers=h["admin"])
    assert back.json()["child_id"] == "AAA0002"  # AAA0001 belongs to the child's history
    hist = c.get("/children/AAA0001/history", headers=h["admin"]).json()
    assert hist["child_id"] == "AAA0002" and [e["child_id"] for e in hist["earlier_ids"]] == ["AAA0001", "BBB0002"]


def test_only_admin_transfers_and_not_to_the_same_area(world):
    c, h = world["c"], world["h"]
    body = {"to_area_code": "BBB", "reason": "x"}
    assert c.post("/children/AAA0001/transfer", json=body, headers=h["organizer"]).status_code == 403
    same = c.post("/children/AAA0001/transfer", json={"to_area_code": "AAA", "reason": "x"}, headers=h["admin"])
    assert same.status_code == 409
    no_reason = c.post("/children/AAA0001/transfer", json={"to_area_code": "BBB", "reason": " "},
                       headers=h["admin"])
    assert no_reason.status_code == 422


def _state(c, h, to, note=""):
    return c.post("/children/AAA0001/years/2026/state", json={"to_state": to, "note": note}, headers=h)


def test_child_year_follows_the_transition_table(world):
    c, h = world["c"], world["h"]
    assert _state(c, h["organizer"], "verified").status_code == 409  # imported can't jump to verified
    assert _state(c, h["employee"], "documents_received").status_code == 200
    assert _state(c, h["employee"], "verified").status_code == 403  # uploaders don't verify
    assert _state(c, h["organizer"], "failed").status_code == 422  # a failure needs a note
    assert _state(c, h["organizer"], "failed", "photo blurred").status_code == 200
    assert _state(c, h["employee"], "documents_received").status_code == 200  # re-upload
    assert _state(c, h["organizer"], "verified").status_code == 200
    assert _state(c, h["organizer"], "documents_received", "reopen").status_code == 403  # admin only
    r = _state(c, h["admin"], "documents_received", "wrong photo")
    assert r.status_code == 200 and r.json()["data_status"] == "documents_received"
    with main.SessionLocal() as db:
        n = db.execute(select(main.AuditLog).where(main.AuditLog.action == "CHILD_YEAR_STATE")).scalars().all()
    assert len(n) == 5  # one audit row per accepted change


def test_database_refuses_an_unknown_state(world):
    with psycopg.connect(libpq_url(TEST_DB_URL)) as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE annual_records SET data_status = 'whatever'")
