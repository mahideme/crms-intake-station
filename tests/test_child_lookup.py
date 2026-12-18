"""Child ID registry lookup and login details (audit T1-7, part of T1-8)."""

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from crms_service_client import CRMSServiceClient
from factories import add_area, add_user, login_headers


@pytest.fixture
def world(fresh_db):
    with main.SessionLocal() as db:
        aby = add_area(db, "ABY")
        bed = add_area(db, "BED")
        db.add_all(
            [
                main.Child(child_id="ABY0001", area_id=aby.id, full_name="Child A", status="active"),
                main.Child(child_id="BED0001", area_id=bed.id, full_name="Child B"),
            ]
        )
        org = add_user(db, "u-org-aby", "organizer", "ABY")
        org.password_hash = main.hash_password("pw")
        h = login_headers(db, "u-org-aby")
        db.commit()
    yield {"client": TestClient(main.app), "h": h}


def test_lookup_known_child_in_own_region(world):
    r = world["client"].get("/children/ABY0001", headers=world["h"])
    assert r.status_code == 200, r.text
    assert r.json() == {"child_id": "ABY0001", "area_code": "ABY", "full_name": "Child A", "status": "active"}


@pytest.mark.parametrize("child_id", ["ABY0002", "BED0001"])
def test_unknown_and_other_region_children_look_the_same(world, child_id):
    r = world["client"].get(f"/children/{child_id}", headers=world["h"])
    assert r.status_code == 404
    assert r.json()["detail"] == "Child not found in your regions"


def test_lookup_needs_login(world):
    assert world["client"].get("/children/ABY0001").status_code == 401


def test_login_returns_user_details(world):
    r = world["client"].post("/session/login", json={"username": "u-org-aby", "password": "pw"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["user_id"] == "u-org-aby"
    assert body["username"] == "u-org-aby"
    assert body["full_name"] == "u-org-aby"
    assert body["role"] == "organizer"


def _client_over_testclient(tc):
    """A CRMSServiceClient whose HTTP calls go to the in-process API."""
    c = CRMSServiceClient(base_url="http://testserver")
    c._client = tc
    return c


def test_service_client_lookup_returns_none_for_unknown(world):
    c = _client_over_testclient(world["client"])
    c.login("u-org-aby", "pw")
    assert c.lookup_child("ABY0001")["full_name"] == "Child A"
    assert c.lookup_child("BED0001") is None
    assert c.lookup_child("NOPE") is None


def test_service_client_sends_failure_reason():
    seen = {}

    def handler(request):
        import json

        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"batch_child_id": "x", "work_state": "Failed"})

    c = CRMSServiceClient(base_url="http://testserver")
    c._client = httpx.Client(base_url="http://testserver", transport=httpx.MockTransport(handler))
    c.finish_child("x", outcome="failed", failure_reason="blurry")
    assert seen == {"outcome": "failed", "failure_reason": "blurry"}
    c.finish_child("x", outcome="failed", notes="old name")
    assert seen["failure_reason"] == "old name"
