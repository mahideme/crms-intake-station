"""Enum validation and safe file names (audit T0-2: SEC-03)."""

import io

import pytest
from factories import add_area, add_batch, add_user, login_headers
from fastapi.testclient import TestClient
from PIL import Image

import main


@pytest.fixture
def org(fresh_db):
    with main.SessionLocal() as db:
        aby = add_area(db, "ABY")
        db.add(main.Child(child_id="ABY0001", area_id=aby.id, full_name="Child A"))
        add_user(db, "u-org", "organizer", "ABY")
        headers = login_headers(db, "u-org")
        batch = add_batch(db, "ABY")
        db.commit()
        yield {"client": TestClient(main.app), "headers": headers, "batch_id": batch.batch_id}


def _jpeg(name="ABY0001_photo.jpg"):
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), color="blue").save(buf, format="JPEG")
    buf.seek(0)
    return {"file": (name, buf, "image/jpeg")}


@pytest.mark.parametrize(
    "field,value",
    [
        ("task_type", "../../x"),
        ("task_type", "x" * 60),
        ("intake_method", "carrier_pigeon"),
        ("intake_method", "..\\..\\windows"),
    ],
)
def test_create_batch_rejects_unknown_values(org, field, value):
    body = {"area_code": "ABY", "task_type": "photo_verification", "reporting_year": 2026, "intake_method": "folder"}
    body[field] = value
    r = org["client"].post("/batches", headers=org["headers"], json=body)
    assert r.status_code == 422, r.text


def test_create_batch_accepts_known_values(org):
    body = {"area_code": "ABY", "task_type": "document_intake", "reporting_year": 2026, "intake_method": "usb_sd"}
    r = org["client"].post("/batches", headers=org["headers"], json=body)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("doc_type", ["../../x", "..\\..\\x", "photo/../../x", "C:", "x" * 31, ""])
def test_upload_rejects_unknown_doc_type(org, doc_type):
    r = org["client"].post(
        f"/batches/{org['batch_id']}/documents",
        headers=org["headers"],
        data={"doc_type": doc_type},
        files=_jpeg(),
    )
    assert r.status_code == 422, r.text


def test_upload_with_known_doc_type_is_suggested_not_confirmed(org):
    r = org["client"].post(
        f"/batches/{org['batch_id']}/documents",
        headers=org["headers"],
        data={"doc_type": "child_photo"},
        files=_jpeg(),
    )
    assert r.status_code == 200, r.text
    assert r.json()["match_status"] == "suggested"


@pytest.mark.parametrize(
    "value",
    [
        "../x", "..", "a/b", "a\\b", "C:", "CON", "con", "NUL", "COM1", "lpt9",
        "CON.txt", "ABY0001\n", "", "a b", "x" * 65,
    ],
)
def test_safe_component_refuses_path_tricks(value):
    with pytest.raises(main.HTTPException):
        main.safe_component(value, "test")


@pytest.mark.parametrize("value", ["ABY0001", "NEK-BKO", "photo_verification"])
def test_safe_component_allows_normal_names(value):
    assert main.safe_component(value, "test") == value


def test_path_inside_refuses_escape(tmp_path):
    with pytest.raises(main.HTTPException):
        main.path_inside(tmp_path, "..", "outside.jpg")
    assert main.path_inside(tmp_path, "a", "b.jpg") == (tmp_path / "a" / "b.jpg").resolve()
