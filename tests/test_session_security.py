"""Hashed session tokens, forced password change and user admin (audit T1-9, SEC-04/SEC-05)."""

import pytest
from fastapi.testclient import TestClient

import main
from factories import add_area, add_user


@pytest.fixture
def c(fresh_db):
    with main.SessionLocal() as db:
        add_area(db, "ABY")
        admin = add_user(db, "u-admin", "admin", None)
        admin.password_hash = main.hash_password("admin-pass-123")
        org = add_user(db, "u-org", "organizer", "ABY")
        org.password_hash = main.hash_password("org-pass-1234")
        db.commit()
    return TestClient(main.app)


def _login(c, user, pw):
    r = c.post("/session/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return r.json(), {"Authorization": f"Bearer {r.json()['session_token']}"}


def test_sessions_table_never_holds_the_raw_token(c):
    body, _ = _login(c, "u-org", "org-pass-1234")
    with main.SessionLocal() as db:
        stored = [s.session_token for s in db.query(main.SessionRecord).all()]
    assert body["session_token"] not in stored
    assert main.hash_session_token(body["session_token"]) in stored


def test_stored_hash_cannot_be_used_as_a_token(c):
    _login(c, "u-org", "org-pass-1234")
    with main.SessionLocal() as db:
        stored = db.query(main.SessionRecord).first().session_token
    r = c.get("/children/X", headers={"Authorization": f"Bearer {stored}"})
    assert r.status_code == 401


def test_admin_creates_user_who_must_change_password(c):
    _, ah = _login(c, "u-admin", "admin-pass-123")
    r = c.post(
        "/admin/users",
        headers=ah,
        json={
            "username": "new.emp",
            "full_name": "New Employee",
            "role": "employee",
            "assigned_cluster": "ABY",
            "temporary_password": "temp-pass-123",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["must_change_password"] is True

    body, h = _login(c, "new.emp", "temp-pass-123")
    assert body["must_change_password"] is True
    # Everything but the password change and logout is refused until then.
    assert c.get("/children/ABY0001", headers=h).status_code == 403

    r = c.post(
        "/session/change-password",
        headers=h,
        json={"current_password": "temp-pass-123", "new_password": "my-own-pass-456"},
    )
    assert r.status_code == 200, r.text
    assert c.get("/children/ABY0001", headers=h).status_code == 404  # allowed now; child just doesn't exist
    _login(c, "new.emp", "my-own-pass-456")


@pytest.mark.parametrize(
    "current,new,status",
    [
        ("wrong-pass-000", "another-pass-1", 401),
        ("org-pass-1234", "short", 422),
        ("org-pass-1234", "u-org", 422),
        ("org-pass-1234", "org-pass-1234", 422),
    ],
)
def test_change_password_rules(c, current, new, status):
    _, h = _login(c, "u-org", "org-pass-1234")
    r = c.post("/session/change-password", headers=h, json={"current_password": current, "new_password": new})
    assert r.status_code == status


def test_change_password_signs_out_other_sessions(c):
    _, h1 = _login(c, "u-org", "org-pass-1234")
    _, h2 = _login(c, "u-org", "org-pass-1234")
    r = c.post(
        "/session/change-password",
        headers=h1,
        json={"current_password": "org-pass-1234", "new_password": "fresh-pass-789"},
    )
    assert r.status_code == 200
    assert c.get("/children/X", headers=h1).status_code == 404
    assert c.get("/children/X", headers=h2).status_code == 401


def test_only_admin_manages_users(c):
    _, h = _login(c, "u-org", "org-pass-1234")
    assert c.get("/admin/users", headers=h).status_code == 403
    r = c.post(
        "/admin/users",
        headers=h,
        json={"username": "x", "full_name": "x", "role": "admin", "temporary_password": "temp-pass-123"},
    )
    assert r.status_code == 403


def test_reset_password_and_deactivate(c):
    _, ah = _login(c, "u-admin", "admin-pass-123")
    _, oh = _login(c, "u-org", "org-pass-1234")

    r = c.post("/admin/users/u-org/reset-password", headers=ah, json={"temporary_password": "reset-pass-123"})
    assert r.status_code == 200, r.text
    assert c.get("/children/X", headers=oh).status_code == 401  # old session ended
    body, oh = _login(c, "u-org", "reset-pass-123")
    assert body["must_change_password"] is True

    r = c.post("/admin/users/u-org/active", headers=ah, json={"is_active": False})
    assert r.status_code == 200
    assert c.post("/session/login", json={"username": "u-org", "password": "reset-pass-123"}).status_code == 401

    assert c.post("/admin/users/u-admin/active", headers=ah, json={"is_active": False}).status_code == 422


def test_admin_rejects_unknown_role_and_duplicate_name(c):
    _, ah = _login(c, "u-admin", "admin-pass-123")
    base = {"full_name": "x", "temporary_password": "temp-pass-123"}
    assert c.post("/admin/users", headers=ah, json={**base, "username": "a", "role": "boss"}).status_code == 422
    assert c.post("/admin/users", headers=ah, json={**base, "username": "u-org", "role": "employee"}).status_code == 409
