"""Batch lists for the desktop: organizers see an area's batches, assign them, employees see their own."""

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from factories import add_area, add_user, login_headers


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def world(fresh_db):
    with main.SessionLocal() as db:
        aby = add_area(db, "ABY")
        add_area(db, "BDR")
        db.add(main.Child(child_id="ABY0001", area_id=aby.id, full_name="A1"))
        db.add(main.Child(child_id="ABY0002", area_id=aby.id, full_name="A2"))
        add_user(db, "u-org", "organizer", "ABY")
        add_user(db, "u-org-bdr", "organizer", "BDR")
        add_user(db, "u-emp", "employee", "ABY")
        add_user(db, "u-emp-bdr", "employee", "BDR")
        h = {u: login_headers(db, u) for u in ("u-org", "u-org-bdr", "u-emp", "u-emp-bdr")}
        db.commit()
    yield {"c": TestClient(main.app), "h": h}


def _batch_with_two_children(w):
    c, h = w["c"], w["h"]["u-org"]
    bid = c.post("/batches", headers=h, json={"area_code": "ABY", "task_type": "photo_verification",
                                              "reporting_year": 2026, "intake_method": "folder"}).json()["batch_id"]
    for cid in ("ABY0001", "ABY0002"):
        r = c.post(f"/batches/{bid}/documents", headers=h, data={"doc_type": "photo_verification"},
                   files={"file": (f"{cid}.png", _png(), "image/png")})
        assert c.post(f"/documents/{r.json()['doc_id']}/confirm", headers=h, json={}).status_code == 200
    return bid


def test_whole_batch_from_list_to_completed(world):
    c, h = world["c"], world["h"]
    bid = _batch_with_two_children(world)

    rows = c.get("/batches", params={"area_code": "aby"}, headers=h["u-org"]).json()
    assert [(r["batch_id"], r["stage"], r["docs_confirmed"]) for r in rows] == [(bid, "Draft", 2)]

    assert c.post(f"/batches/{bid}/confirm", headers=h["u-org"], json={}).status_code == 200
    emps = c.get("/area-employees", params={"area_code": "ABY"}, headers=h["u-org"]).json()
    assert [e["user_id"] for e in emps] == ["u-emp"]  # not the other area's employee
    assert c.post(f"/batches/{bid}/distribute", headers=h["u-org"],
                  json={"employee_user_id": "u-emp"}).status_code == 200

    mine = c.get("/employee/batches", headers=h["u-emp"]).json()
    assert [(r["batch_id"], r["children_pending"]) for r in mine] == [(bid, 2)]
    for _ in range(2):
        nxt = c.get(f"/employee/batches/{bid}/next-child", headers=h["u-emp"]).json()
        r = c.post(f"/employee/batch-children/{nxt['batch_child_id']}/finish", headers=h["u-emp"],
                   json={"outcome": "done"})
        assert r.status_code == 200
    assert c.get("/employee/batches", headers=h["u-emp"]).json() == []  # finished batches drop off
    row = c.get("/batches", params={"area_code": "ABY"}, headers=h["u-org"]).json()[0]
    assert (row["work_status"], row["children_done"], row["assigned_to"]) == ("Completed", 2, "u-emp")


@pytest.mark.parametrize("who, path", [
    ("u-org-bdr", "/batches"),
    ("u-org-bdr", "/area-employees"),
    ("u-emp", "/batches"),
    ("u-emp", "/area-employees"),
])
def test_lists_respect_role_and_area(world, who, path):
    r = world["c"].get(path, params={"area_code": "ABY"}, headers=world["h"][who])
    assert r.status_code == 403


def test_organizer_has_no_employee_list(world):
    assert world["c"].get("/employee/batches", headers=world["h"]["u-org"]).status_code == 403
