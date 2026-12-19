"""T3-7 photo quality advice and T3-8 duplicate children (list, then merge by an admin)."""

import uuid
from datetime import date

import numpy as np
import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageFilter

import main
from conftest import TEST_DB_URL, app_role_url, apply_app_role, libpq_url
from crms import photo_quality
from factories import add_area, add_user, login_headers


def test_quality_flags_blur_and_exposure(tmp_path):
    rng = np.random.default_rng(1)
    sharp = Image.fromarray((rng.random((300, 300)) * 255).astype("uint8")).convert("RGB")
    sharp.save(tmp_path / "sharp.jpg")
    sharp.filter(ImageFilter.GaussianBlur(6)).save(tmp_path / "blur.jpg")
    Image.new("RGB", (200, 200), (10, 10, 10)).save(tmp_path / "dark.jpg")
    Image.new("RGB", (200, 200), (250, 250, 250)).save(tmp_path / "bright.jpg")
    (tmp_path / "bad.jpg").write_bytes(b"not an image")
    assert photo_quality.check(tmp_path / "sharp.jpg")["warnings"] == []
    assert "looks blurred" in photo_quality.check(tmp_path / "blur.jpg")["warnings"]
    assert "too dark" in photo_quality.check(tmp_path / "dark.jpg")["warnings"]
    assert "too bright" in photo_quality.check(tmp_path / "bright.jpg")["warnings"]
    assert photo_quality.check(tmp_path / "bad.jpg")["warnings"] == ["can't read the image"]


@pytest.fixture
def world(fresh_db):
    with main.SessionLocal() as db:
        a, b = add_area(db, "AAA"), add_area(db, "BBB")
        db.add_all([
            main.Child(child_id="AAA1", area_id=a.id, full_name="Abebe Kebede", birth_date=date(2015, 3, 1)),
            main.Child(child_id="AAA2", area_id=a.id, full_name="ABEBE  KEBEDE.", birth_date=None),
            main.Child(child_id="AAA3", area_id=a.id, full_name="Abebe Kebede", birth_date=date(2016, 1, 1)),
            main.Child(child_id="AAA4", area_id=a.id, full_name="Sara Tesfaye"),
            main.Child(child_id="BBB1", area_id=b.id, full_name="Abebe Kebede"),
        ])
        db.flush()
        db.add(main.AnnualRecord(annual_id=str(uuid.uuid4()), child_id="AAA1", reporting_year=2025))
        db.add(main.AnnualRecord(annual_id=str(uuid.uuid4()), child_id="AAA2", reporting_year=2026))
        db.add(main.DocumentPhoto(doc_id="d1", child_id="AAA2", reporting_year=2026, doc_type="child_photo",
                                  original_filename="p.jpg", standardized_filename="p.jpg", storage_path="/x"))
        db.add(main.BankAccount(account_id="b2", child_id="AAA2", beneficiary_name="x", current_last4="0001",
                                current_number_hash="h1", status="verified"))
        add_user(db, "org", "organizer", "AAA")
        add_user(db, "boss", "admin", "AAA")
        h = {u: login_headers(db, u) for u in ("org", "boss")}
        db.commit()
    yield TestClient(main.app), h


def test_list_then_merge(world):
    api, h = world
    pairs = api.get("/duplicates?area_code=AAA", headers=h["org"]).json()
    assert {(p["a"], p["b"]) for p in pairs} == {("AAA1", "AAA2"), ("AAA2", "AAA3")}  # AAA1/AAA3: birth dates differ
    note = {"duplicate_id": "AAA2", "note": "same child entered twice"}
    assert api.post("/children/AAA1/merge", json=note, headers=h["org"]).status_code == 403
    assert api.post("/children/AAA1/merge", json={**note, "duplicate_id": "BBB1"}, headers=h["boss"]).status_code == 422
    r = api.post("/children/AAA1/merge", json=note, headers=h["boss"])
    assert r.status_code == 200, r.text
    with main.SessionLocal() as db:
        assert sorted(x.reporting_year for x in db.query(main.AnnualRecord).filter_by(child_id="AAA1")) == [2025, 2026]
        assert db.get(main.DocumentPhoto, "d1").child_id == "AAA1"
        assert db.query(main.BankAccount).filter_by(child_id="AAA1").one().account_id == "b2"
        assert db.get(main.Child, "AAA2").status == "Merged"
        assert db.query(main.ChildCode).filter_by(old_code="AAA2").one().child_id == "AAA1"
        assert db.query(main.AuditLog).filter_by(action="CHILD_MERGED").count() == 1
    assert api.post("/children/AAA1/merge", json=note, headers=h["boss"]).status_code == 409
    assert {(p["a"], p["b"]) for p in api.get("/duplicates?area_code=AAA", headers=h["org"]).json()} == set()
    d = api.get("/dashboard?year=2026", headers=h["org"]).json()
    assert d["totals"]["children"] == 3  # the merged child isn't counted


def test_merge_refuses_two_records_for_one_year(world):
    api, h = world
    with main.SessionLocal() as db:
        db.add(main.AnnualRecord(annual_id=str(uuid.uuid4()), child_id="AAA1", reporting_year=2026))
        db.commit()
    r = api.post("/children/AAA1/merge", json={"duplicate_id": "AAA2", "note": "same child"}, headers=h["boss"])
    assert r.status_code == 409 and "2026" in r.text


def test_api_login_may_move_a_bank_account(fresh_db):
    apply_app_role()
    with psycopg.connect(app_role_url("postgresql"), autocommit=True) as conn:
        conn.execute("UPDATE bank_accounts SET child_id = child_id WHERE false")
    with psycopg.connect(libpq_url(TEST_DB_URL)) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)


def test_after_merge_old_id_leads_to_kept_child(world):
    api, h = world
    with main.SessionLocal() as db:
        db.add(main.UnmatchedPhoto(id="u1", original_filename="AAA2.jpg", storage_path="/x", area_code="AAA",
                                   reporting_year=2026, matched_child_id="AAA2", is_resolved=True))
        db.add(main.UnmatchedPhoto(id="u2", original_filename="y.jpg", storage_path="/y", area_code="AAA",
                                   reporting_year=2026))
        db.commit()
    assert api.post("/children/AAA1/merge", json={"duplicate_id": "AAA2", "note": "same child"},
                    headers=h["boss"]).status_code == 200
    with main.SessionLocal() as db:
        assert db.get(main.UnmatchedPhoto, "u1").matched_child_id == "AAA1"
        from crms.routes.batches import propose_child_from_filename

        assert propose_child_from_filename(db, "AAA2_photo.jpg", "AAA") == "AAA1"
    r = api.post("/unmatched-photos/u2/match", json={"child_id": "AAA2"}, headers=h["org"])
    assert r.status_code == 200 and r.json()["matched_child_id"] == "AAA1"
    t = api.post("/children/AAA2/transfer", json={"to_area_code": "BBB", "reason": "moved"}, headers=h["boss"])
    assert t.status_code == 409


def test_merge_refuses_children_in_the_same_batch(world):
    api, h = world
    from factories import add_batch

    with main.SessionLocal() as db:
        batch = add_batch(db, "AAA")
        for i, child in enumerate(("AAA1", "AAA2")):
            db.add(main.BatchChild(batch_child_id=str(uuid.uuid4()), batch_id=batch.batch_id, child_id=child,
                                   sort_order=i))
        db.commit()
    r = api.post("/children/AAA1/merge", json={"duplicate_id": "AAA2", "note": "same child"}, headers=h["boss"])
    assert r.status_code == 409 and "batch" in r.text
