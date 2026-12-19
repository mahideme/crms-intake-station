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


def _photo(db, child, year):
    path = main.ORIGINALS_DIR / f"{uuid.uuid4()}.jpg"
    path.write_bytes(_jpeg())
    db.add(main.DocumentPhoto(doc_id=str(uuid.uuid4()), child_id=child, reporting_year=year,
                              doc_type="photo_verification", original_filename="p.jpg",
                              standardized_filename="p.jpg", storage_path=str(path), match_status="confirmed"))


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
    two = c.get("/verification/AAA2/2026", headers=h["organizer"]).json()
    assert two["mode"] == "2-way" and two["first"] is None
    assert c.get("/verification/AAA1/2026", headers=h["employee"]).status_code == 403
    assert c.get("/verification/BBB1/2026", headers=h["organizer"]).status_code == 404


def test_fail_then_reupload_then_verify(world):
    c, h = world
    assert c.post("/verification/AAA1/2026", json={"outcome": "mismatch"}, headers=h["organizer"]).status_code == 422
    r = c.post("/verification/AAA1/2026", json={"outcome": "mismatch", "note": "different face"},
               headers=h["organizer"])
    assert r.status_code == 200 and r.json()["data_status"] == "failed"
    failed = c.get("/verification-queue?area_code=AAA&year=2026&state=failed", headers=h["employee"]).json()
    assert [(f["child_id"], f["last_outcome"], f["last_note"]) for f in failed] == [
        ("AAA1", "mismatch", "different face")]

    up = c.post("/verification/AAA1/2026/photo", files={"file": ("new.jpg", _jpeg(), "image/jpeg")},
                headers=h["employee"])
    assert up.status_code == 200, up.text
    assert up.json() == {"doc_id": up.json()["doc_id"], "revision": 2, "data_status": "documents_received"}
    ready = c.get("/verification-queue?area_code=AAA&year=2026", headers=h["employee"]).json()
    assert [(q["child_id"], q["badge"]) for q in ready] == [("AAA1", "Ready for re-verification"), ("AAA2", None)]
    with main.SessionLocal() as db:
        revs = db.query(main.DocumentPhoto).filter_by(child_id="AAA1", reporting_year=2026).all()
    assert sorted((d.revision_number or 1, d.is_active_revision) for d in revs) == [(1, False), (2, True)]

    comp = c.get("/verification/AAA1/2026", headers=h["organizer"]).json()
    assert comp["current"]["revision"] == 2 and len(comp["decisions"]) == 1
    ok = c.post("/verification/AAA1/2026", json={"outcome": "match"}, headers=h["organizer"])
    assert ok.json()["data_status"] == "verified"
    again = c.post("/verification/AAA1/2026", json={"outcome": "match"}, headers=h["organizer"])
    assert again.status_code == 409  # already verified


def test_reupload_only_for_failed_years(world):
    c, h = world
    r = c.post("/verification/AAA2/2026/photo", files={"file": ("n.jpg", _jpeg(), "image/jpeg")},
               headers=h["employee"])
    assert r.status_code == 409
