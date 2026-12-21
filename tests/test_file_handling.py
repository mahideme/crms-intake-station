"""Files on disk stay in step with the database (audit T1-10)."""

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import crms.routes.batches
import main
from factories import add_area, add_batch, add_doc, add_user, login_headers


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buf, format="PNG")
    return buf.getvalue()


def _files(folder):
    return {p for p in folder.rglob("*") if p.is_file()}


@pytest.fixture
def world(fresh_db):
    with main.SessionLocal() as db:
        aby = add_area(db, "ABY")
        db.add(main.Child(child_id="ABY0001", area_id=aby.id, full_name="A1"))
        add_user(db, "u-org", "organizer", "ABY")
        batch = add_batch(db, "ABY")
        doc = add_doc(db, batch, "ABY0001", content=b"original-bytes")
        h = login_headers(db, "u-org")
        db.commit()
        yield {"client": TestClient(main.app), "h": h, "batch": batch.batch_id, "doc": doc.doc_id,
               "path": main.Path(doc.storage_path)}


def _confirm_all(w):
    c = w["client"]
    assert c.post(f"/documents/{w['doc']}/confirm", headers=w["h"], json={}).status_code == 200
    return c.post(f"/batches/{w['batch']}/confirm", headers=w["h"], json={"acknowledge_issues": False})


def test_failed_upload_leaves_no_orphan_file(world, monkeypatch):
    before = _files(main.ORIGINALS_DIR) | _files(main.STAGING_DIR)

    def broken_audit(*a, **k):
        raise RuntimeError("database went away")

    monkeypatch.setattr(crms.routes.batches, "audit", broken_audit)
    r = world["client"].post(
        f"/batches/{world['batch']}/documents",
        headers=world["h"],
        data={"doc_type": "photo_verification"},
        files={"file": ("ABY0001.png", _png(), "image/png")},
    )
    assert r.status_code == 500 and r.headers.get("X-Request-ID")  # the staff member can quote the ID
    assert _files(main.ORIGINALS_DIR) | _files(main.STAGING_DIR) == before


def test_file_that_is_not_an_image_is_refused_not_a_crash(world):
    before = _files(main.ORIGINALS_DIR) | _files(main.STAGING_DIR)
    r = world["client"].post(
        f"/batches/{world['batch']}/documents",
        headers=world["h"],
        data={"doc_type": "photo_verification"},
        files={"file": ("ABY0001.jpg", b"not an image", "image/jpeg")},
    )
    assert r.status_code == 422, r.text
    assert _files(main.ORIGINALS_DIR) | _files(main.STAGING_DIR) == before


def _send_with_key(world, key):
    return world["client"].post(
        f"/batches/{world['batch']}/documents",
        headers={**world["h"], "Idempotency-Key": key},
        data={"doc_type": "photo_verification"},
        files={"file": ("ABY0001.png", _png(), "image/png")},
    )


def test_desktop_idempotency_key_fits_and_replays(world):
    """The desktop app's key used to be ~120 characters and every upload from the app was a 500."""
    import intake_sync

    key = intake_sync.upload_key(world["batch"], "a" * 64, "photo_verification")
    first, again = _send_with_key(world, key), _send_with_key(world, key)
    assert first.status_code == 200, first.text
    assert again.json()["status"] == "idempotent_replay" and again.json()["doc_id"] == first.json()["doc_id"]


def test_too_long_idempotency_key_is_refused_not_a_crash(world):
    assert _send_with_key(world, "k" * 101).status_code == 422


def test_successful_upload_keeps_one_original(world):
    before = _files(main.ORIGINALS_DIR)
    r = world["client"].post(
        f"/batches/{world['batch']}/documents",
        headers=world["h"],
        data={"doc_type": "photo_verification"},
        files={"file": ("ABY0001.png", _png(), "image/png")},
    )
    assert r.status_code == 200, r.text
    assert len(_files(main.ORIGINALS_DIR) - before) == 1
    assert not _files(main.STAGING_DIR)


def test_confirm_copies_verified_file_without_leftovers(world):
    r = _confirm_all(world)
    assert r.status_code == 200, r.text
    copies = [p for p in _files(main.ORGANIZED_DIR) if world["doc"][:8] in p.name]
    assert len(copies) == 1 and copies[0].read_bytes() == b"original-bytes"
    assert not [p for p in _files(main.ORGANIZED_DIR) if p.name.endswith(".tmp")]


def test_confirm_refuses_missing_original(world):
    world["path"].unlink()
    r = _confirm_all(world)
    assert r.status_code == 409
    assert world["doc"] in r.json()["detail"]["doc_ids"]
    with main.SessionLocal() as db:
        assert db.get(main.Batch, world["batch"]).stage == "Draft"


def test_confirm_refuses_changed_original(world):
    world["path"].write_bytes(b"tampered")
    r = _confirm_all(world)
    assert r.status_code == 409
    assert not [p for p in _files(main.ORGANIZED_DIR) if world["doc"][:8] in p.name]
    with main.SessionLocal() as db:
        assert db.get(main.Batch, world["batch"]).stage == "Draft"


def test_preview_written_whole(world):
    img = main.ORIGINALS_DIR / "preview_src.png"
    img.write_bytes(_png())
    out = main.build_preview(img, "doc-preview-test", 64)
    with Image.open(out) as im:
        im.verify()
    assert not [p for p in _files(main.PREVIEW_CACHE_DIR) if p.name.endswith(".tmp")]
