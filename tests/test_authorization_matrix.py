"""Every endpoint against every role and region (audit T1-1).

Each row says which roles may call the endpoint. Anyone else, anyone from another
region, and anyone not signed in must be refused (401/403/404), never served.
"""

import uuid

import pytest
from fastapi.testclient import TestClient

import main
from factories import add_area, add_batch, add_doc, add_user, login_headers

ALL = {"organizer", "employee", "admin"}


@pytest.fixture(scope="module")
def world():
    from conftest import reset_database

    reset_database()
    with main.SessionLocal() as db:
        aby = add_area(db, "ABY")
        add_area(db, "BED")
        db.add(main.Child(child_id="ABY0001", area_id=aby.id, full_name="A1"))
        for role in ALL:
            add_user(db, f"aby-{role}", role, "ABY")
        add_user(db, "bed-organizer", "organizer", "BED")
        add_user(db, "bed-employee", "employee", "BED")
        batch = add_batch(db, "ABY", stage="Distributed", assigned_user_id="aby-employee", work_status="In Progress")
        doc = add_doc(db, batch, "ABY0001")
        bc = main.BatchChild(batch_child_id=str(uuid.uuid4()), batch_id=batch.batch_id, child_id="ABY0001",
                             sort_order=1)
        up = main.UnmatchedPhoto(id=str(uuid.uuid4()), original_filename="x.jpg", storage_path="/x.jpg",
                                 area_code="ABY", reporting_year=2026, reason="t", uploaded_by="aby-organizer",
                                 is_resolved=False)
        db.add_all([bc, up])
        db.flush()
        ids = {"batch": batch.batch_id, "doc": doc.doc_id, "bc": bc.batch_child_id, "up": up.id}
        heads = {u: login_headers(db, u) for u in [f"aby-{r}" for r in ALL] + ["bed-organizer", "bed-employee"]}
        db.commit()
    return TestClient(main.app, raise_server_exceptions=False), ids, heads


# (method, path, json body, roles allowed, scoped to the batch's region ABY)
ENDPOINTS = [
    ("get", "/admin/users", None, {"admin"}, False),
    ("post", "/admin/users", {"username": "n", "full_name": "N", "role": "employee", "temporary_password": "x" * 12},
     {"admin"}, False),
    ("post", "/admin/users/aby-employee/reset-password", {"temporary_password": "y" * 12}, {"admin"}, False),
    ("post", "/admin/users/aby-employee/active", {"is_active": True}, {"admin"}, False),
    ("post", "/admin/users/aby-employee/role", {"role": "employee", "assigned_cluster": "ABY"}, {"admin"}, False),
    ("get", "/admin/backup", None, {"admin"}, False),
    ("post", "/admin/backup/folder", {"folder": "/nowhere"}, {"admin"}, False),
    ("post", "/admin/backup/run", None, {"admin"}, False),
    ("get", "/children/ABY0001", None, ALL, True),
    ("post", "/batches", {"area_code": "ABY", "task_type": "photo_verification", "reporting_year": 2026,
                          "intake_method": "folder"}, {"organizer"}, True),
    ("post", "/documents/{doc}/confirm", {}, {"organizer"}, True),
    ("post", "/batches/{batch}/confirm", {"acknowledge_issues": False}, {"organizer"}, True),
    ("post", "/batches/{batch}/distribute", {"employee_user_id": "aby-employee"}, {"organizer"}, True),
    ("post", "/unmatched-photos/{up}/match", {"child_id": "ABY0001"}, {"organizer"}, True),
    ("get", "/employee/batches/{batch}/next-child", None, {"employee"}, True),
    ("post", "/employee/batch-children/{bc}/finish", {"outcome": "Completed"}, {"employee"}, True),
    ("get", "/files/{doc}/preview", None, ALL, True),
]
REFUSED = {401, 403, 404}


def test_upload_matrix(world):
    """Upload is multipart, so it is checked apart from the JSON table above."""
    client, ids, heads = world
    path = f"/batches/{ids['batch']}/documents"

    def up(h):
        return client.post(path, headers=h, data={"doc_type": "photo_verification"},
                           files={"file": ("ABY0001.jpg", b"x", "image/jpeg")}).status_code

    assert up({}) == 401
    for who in ("aby-employee", "aby-admin", "bed-organizer", "bed-employee"):
        assert up(heads[who]) in REFUSED, who


def _call(client, method, path, body, headers):
    return getattr(client, method)(path, headers=headers, **({"json": body} if body is not None else {}))


@pytest.mark.parametrize("method,path,body,allowed,scoped", ENDPOINTS, ids=[e[1] for e in ENDPOINTS])
def test_matrix(world, method, path, body, allowed, scoped):
    client, ids, heads = world
    path = path.format(**ids)
    assert _call(client, method, path, body, {}).status_code == 401

    for role in ALL - allowed:
        r = _call(client, method, path, body, heads[f"aby-{role}"])
        assert r.status_code in REFUSED, f"{role} got {r.status_code} on {path}"

    if scoped:
        for role in allowed - {"admin"}:
            r = _call(client, method, path, body, heads[f"bed-{role}"])
            assert r.status_code in REFUSED, f"other-region {role} got {r.status_code} on {path}"


def test_overlapping_coverage_still_grants_access(fresh_db):
    from datetime import date, timedelta

    with main.SessionLocal() as db:
        aby = add_area(db, "ABY")
        add_area(db, "BED")
        db.add(main.Child(child_id="ABY0001", area_id=aby.id, full_name="A1"))
        add_user(db, "cover", "organizer", "BED")
        for _ in range(2):
            db.add(main.RegionCoverage(coverage_id=str(uuid.uuid4()), user_id="cover", area_code="ABY",
                                       starts_on=date.today() - timedelta(days=1),
                                       ends_on=date.today() + timedelta(days=1)))
        h = login_headers(db, "cover")
        db.commit()
    assert TestClient(main.app).get("/children/ABY0001", headers=h).status_code == 200


def test_health_reports_low_disk(monkeypatch):
    import collections

    usage = collections.namedtuple("u", "total used free")
    monkeypatch.setattr(main.shutil, "disk_usage", lambda _: usage(10, 9, 1))
    r = TestClient(main.app).get("/health")
    assert r.status_code == 503 and "disk" in r.json()["detail"]["problems"][0]
