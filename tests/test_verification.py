"""T3-2 photo verification (3-way / 2-way, 4 outcomes) and T3-3 failed queue with re-upload."""

import io
import uuid

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from factories import add_area, add_user, login_headers


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(buf, "JPEG")
    return buf.getvalue()


def _photo(db, child, year, doc_type="child_photo", match_status="confirmed"):
    path = main.ORIGINALS_DIR / f"{uuid.uuid4()}.jpg"
    path.write_bytes(_jpeg())
    doc_id = str(uuid.uuid4())
    db.add(main.DocumentPhoto(doc_id=doc_id, child_id=child, reporting_year=year,
                              doc_type=doc_type, original_filename="p.jpg",
                              standardized_filename="p.jpg", storage_path=str(path), match_status=match_status))
    return doc_id


@pytest.fixture
def world(fresh_db):
    with main.SessionLocal() as db:
        a, b = add_area(db, "AAA"), add_area(db, "BBB")
        db.add_all([main.Child(child_id="AAA1", area_id=a.id, full_name="Old child"),
                    main.Child(child_id="AAA2", area_id=a.id, full_name="New child"),
                    main.Child(child_id="BBB1", area_id=b.id, full_name="Elsewhere")])
        db.flush()
        for child in ("AAA1", "AAA2", "BBB1"):
            db.add(main.AnnualRecord(annual_id=str(uuid.uuid4()), child_id=child, reporting_year=2026,
                                     data_status="documents_received"))
        for year in (2024, 2025, 2026):
            _photo(db, "AAA1", year)
        _photo(db, "AAA2", 2025)
        _photo(db, "AAA2", 2026)
        _photo(db, "BBB1", 2026)
        _photo(db, "AAA1", 2026, doc_type="photo_verification")  # code card: never the face photo here
        _photo(db, "AAA2", 2026, match_status="suggested")  # not confirmed: ignored
        for role in ("organizer", "employee"):
            add_user(db, role, role, "AAA")
        h = {r: login_headers(db, r) for r in ("organizer", "employee")}
        db.commit()
    yield TestClient(main.app), h


def test_comparison_is_3_way_with_history_and_2_way_for_a_second_year_child(world):
    c, h = world
    three = c.get("/verification/AAA1/2026", headers=h["organizer"]).json()
    assert three["mode"] == "3-way"
    assert [three[k]["reporting_year"] for k in ("current", "previous", "first")] == [2026, 2025, 2024]
    assert three["current"]["doc_type"] == "child_photo"
    two = c.get("/verification/AAA2/2026", headers=h["organizer"]).json()
    assert two["mode"] == "2-way" and two["first"] is None
    with main.SessionLocal() as db:
        confirmed = db.query(main.DocumentPhoto).filter_by(child_id="AAA2", reporting_year=2026,
                                                           match_status="confirmed").one()
    assert two["current"]["doc_id"] == confirmed.doc_id
    assert c.get("/verification/AAA1/2026", headers=h["employee"]).status_code == 403
    assert c.get("/verification/BBB1/2026", headers=h["organizer"]).status_code == 404


def test_fail_then_reupload_then_verify(world):
    c, h = world
    shown = c.get("/verification/AAA1/2026", headers=h["organizer"]).json()["current"]["doc_id"]
    bad = {"outcome": "mismatch", "photo_id": shown}
    assert c.post("/verification/AAA1/2026", json=bad, headers=h["organizer"]).status_code == 422
    r = c.post("/verification/AAA1/2026", json={**bad, "note": "different face"}, headers=h["organizer"])
    assert r.status_code == 200 and r.json()["data_status"] == "failed"
    failed = c.get("/verification-queue?area_code=AAA&year=2026&state=failed", headers=h["employee"]).json()
    assert [(f["child_id"], f["last_outcome"], f["last_note"]) for f in failed] == [
        ("AAA1", "mismatch", "different face")]

    up = c.post("/verification/AAA1/2026/photo", files={"file": ("new.jpg", _jpeg(), "image/jpeg")},
                headers=h["employee"])
    assert up.status_code == 200, up.text
    assert (up.json()["revision"], up.json()["data_status"]) == (2, "documents_received")
    assert up.json()["quality"]["warnings"] == ["looks blurred"]  # a plain red square has no edges
    ready = c.get("/verification-queue?area_code=AAA&year=2026", headers=h["employee"]).json()
    assert [(q["child_id"], q["badge"]) for q in ready] == [("AAA1", "Ready for re-verification"), ("AAA2", None)]
    with main.SessionLocal() as db:
        revs = db.query(main.DocumentPhoto).filter_by(child_id="AAA1", reporting_year=2026).all()
    assert sorted((d.doc_type, d.revision_number or 1, d.is_active_revision) for d in revs) == [
        ("child_photo", 1, False), ("child_photo", 2, True), ("photo_verification", 1, True)]

    stale = c.post("/verification/AAA1/2026", json={"outcome": "match", "photo_id": shown}, headers=h["organizer"])
    assert stale.status_code == 409  # the verifier's screen still shows the old photo
    comp = c.get("/verification/AAA1/2026", headers=h["organizer"]).json()
    assert comp["current"]["revision"] == 2 and len(comp["decisions"]) == 1
    match = {"outcome": "match", "photo_id": comp["current"]["doc_id"]}
    ok = c.post("/verification/AAA1/2026", json=match, headers=h["organizer"])
    assert ok.json()["data_status"] == "verified"
    again = c.post("/verification/AAA1/2026", json=match, headers=h["organizer"])
    assert again.status_code == 409  # already verified


def test_reupload_only_for_failed_years(world):
    c, h = world
    r = c.post("/verification/AAA2/2026/photo", files={"file": ("n.jpg", _jpeg(), "image/jpeg")},
               headers=h["employee"])
    assert r.status_code == 409


def test_confirming_a_batch_puts_child_years_in_the_verify_list(fresh_db):
    """Confirmed photos move the child's year to documents_received; the year is started if missing."""
    from factories import add_batch, add_doc

    with main.SessionLocal() as db:
        a = add_area(db, "CCC")
        db.add_all([main.Child(child_id=c, area_id=a.id, full_name=c) for c in ("CCC1", "CCC2", "CCC3")])
        db.flush()
        db.add(main.AnnualRecord(annual_id=str(uuid.uuid4()), child_id="CCC1", reporting_year=2026,
                                 data_status="imported"))
        db.add(main.AnnualRecord(annual_id=str(uuid.uuid4()), child_id="CCC3", reporting_year=2026,
                                 data_status="verified"))
        add_user(db, "org", "organizer", "CCC")
        batch = add_batch(db, "CCC")
        for child in ("CCC1", "CCC2", "CCC3"):
            add_doc(db, batch, child, match_status="confirmed")
        h = login_headers(db, "org")
        batch_id = batch.batch_id
        db.commit()
    c = TestClient(main.app)
    r = c.post(f"/batches/{batch_id}/confirm", json={"acknowledge_issues": False}, headers=h)
    assert r.status_code == 200, r.text
    with main.SessionLocal() as db:
        states = {x.child_id: x.data_status for x in db.query(main.AnnualRecord).all()}
    assert states == {"CCC1": "documents_received", "CCC2": "documents_received", "CCC3": "verified"}
    queue = c.get("/verification-queue?area_code=CCC&year=2026", headers=h).json()
    assert [q["child_id"] for q in queue] == ["CCC1", "CCC2"]
