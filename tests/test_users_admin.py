"""Users screen support: area checks on user creation, the first-admin script, and the admin-only screen."""

import importlib.util
import os

import pytest
from fastapi.testclient import TestClient

import main
from conftest import REPO_ROOT
from factories import add_area, add_user, login_headers


def _script():
    spec = importlib.util.spec_from_file_location("create_admin", REPO_ROOT / "scripts" / "create_admin.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_new_users_need_a_real_area_unless_admin(fresh_db):
    with main.SessionLocal() as db:
        add_area(db, "ABY")
        add_user(db, "u-admin", "admin", None)
        h = login_headers(db, "u-admin")
        db.commit()
    c = TestClient(main.app)
    body = {"username": "e1", "full_name": "E One", "role": "employee", "temporary_password": "temp-pass-123"}
    assert c.post("/admin/users", headers=h, json=body).status_code == 422  # no area
    assert c.post("/admin/users", headers=h, json={**body, "assigned_cluster": "ZZZ"}).status_code == 422
    r = c.post("/admin/users", headers=h, json={**body, "assigned_cluster": "aby"})
    assert r.status_code == 200 and r.json()["assigned_cluster"] == "ABY"
    admin = {**body, "username": "a2", "role": "admin"}
    assert c.post("/admin/users", headers=h, json=admin).status_code == 200


def test_admin_adds_and_turns_off_areas(fresh_db):
    with main.SessionLocal() as db:
        add_user(db, "u-admin", "admin", None)
        add_user(db, "u-org", "organizer", None)
        h, oh = login_headers(db, "u-admin"), login_headers(db, "u-org")
        db.commit()
    c = TestClient(main.app)
    assert c.post("/admin/areas", headers=oh, json={"area_code": "NEW", "macro_region": "R"}).status_code == 403
    assert c.post("/admin/areas", headers=h, json={"area_code": "AB1", "macro_region": "R"}).status_code == 422
    r = c.post("/admin/areas", headers=h, json={"area_code": "new", "macro_region": "Region 1"})
    assert r.status_code == 200 and r.json()["area_code"] == "NEW"
    assert c.post("/admin/areas", headers=h, json={"area_code": "NEW", "macro_region": "R"}).status_code == 409
    assert c.post("/admin/areas/NEW/active", headers=h, json={"is_active": False}).json()["is_active"] is False
    body = {"username": "e1", "full_name": "E", "role": "employee", "assigned_cluster": "NEW",
            "temporary_password": "temp-pass-123"}
    assert c.post("/admin/users", headers=h, json=body).status_code == 422  # area is off
    c.post("/admin/areas/NEW/active", headers=h, json={"is_active": True})
    assert c.post("/admin/users", headers=h, json=body).status_code == 200
    assert [a["area_code"] for a in c.get("/admin/areas", headers=h).json()] == ["NEW"]
    with main.SessionLocal() as db:
        assert db.query(main.AuditLog).filter(main.AuditLog.action.like("AREA_%")).count() == 3


def test_first_admin_only_on_a_database_without_admins(fresh_db):
    mod = _script()
    with main.SessionLocal() as db:
        assert "at least" in mod.create_first_admin(db, "boss", "Boss", "short")
        assert "not be the user name" in mod.create_first_admin(db, "boss-person", "Boss", "boss-person")
        user = mod.create_first_admin(db, " boss ", "The Boss", "long-enough-pw")
        assert not isinstance(user, str) and user.role == "admin" and not user.must_change_password
        db.commit()
    with main.SessionLocal() as db:
        assert "already exists" in mod.create_first_admin(db, "boss2", "Second", "long-enough-pw")
        assert db.query(main.AuditLog).filter_by(action="USER_CREATED").count() == 1
    r = TestClient(main.app).post("/session/login", json={"username": "boss", "password": "long-enough-pw"})
    assert r.status_code == 200 and r.json()["role"] == "admin"


def test_users_screen_only_for_admins(monkeypatch, tmp_path):
    pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from crms_desktop.window import CRMSIntakeStationWindow
    from crms_service_client import SessionInfo

    monkeypatch.chdir(tmp_path)
    app = QApplication.instance() or QApplication([])
    win = CRMSIntakeStationWindow()
    monkeypatch.setattr(win, "on_check_health", lambda: None)
    assert not win.nav_buttons["Users"].isVisibleTo(win)
    win._on_login_ok(SessionInfo("t", "o", "org1", "Org", "organizer", "ABY"))
    assert not win.nav_buttons["Users"].isVisibleTo(win)
    win._on_login_ok(SessionInfo("t", "a", "admin", "Admin", "admin", None))
    assert win.nav_buttons["Users"].isVisibleTo(win)
    win._on_users([{"user_id": "x", "username": "emp1", "full_name": "E", "role": "employee",
                    "assigned_cluster": "ABY", "is_active": False, "must_change_password": True}])
    win._on_areas([{"area_code": "ABY", "macro_region": "R", "zone": None, "woreda": None, "is_active": False}])
    assert "(off)" in win.areas_list.item(0).text()
    win.users_table.selectRow(0)
    assert win.users_active_btn.text() == "Activate" and win.users_reset_btn.isEnabled()
    win._on_logout_ok()
    assert not win.nav_buttons["Users"].isVisibleTo(win) and win.users_table.rowCount() == 0
    assert win.areas_list.count() == 0
    win.client.close()
    win.deleteLater()
    app.processEvents()


def test_two_admins_at_the_same_moment(fresh_db):
    """Same new name twice: one is told it's taken. Turning each other off: one admin always stays."""
    from concurrent.futures import ThreadPoolExecutor

    with main.SessionLocal() as db:
        add_area(db, "ABY")
        add_user(db, "u-a", "admin", None)
        add_user(db, "u-b", "admin", None)
        ha, hb = login_headers(db, "u-a"), login_headers(db, "u-b")
        db.commit()
    c = TestClient(main.app)

    def both(first, second):
        with ThreadPoolExecutor(2) as pool:
            return sorted(f.result().status_code for f in [pool.submit(first), pool.submit(second)])

    for i in range(5):
        body = {"username": f"same{i}", "full_name": "S", "role": "employee", "assigned_cluster": "ABY",
                "temporary_password": "temp-pass-123"}
        assert both(lambda b=body: c.post("/admin/users", headers=ha, json=b),
                    lambda b=body: c.post("/admin/users", headers=hb, json=b)) == [200, 409]
    codes = both(lambda: c.post("/admin/users/u-b/active", headers=ha, json={"is_active": False}),
                 lambda: c.post("/admin/users/u-a/active", headers=hb, json={"is_active": False}))
    assert codes in ([200, 401], [200, 409])  # 401: already signed out by the other admin
    with main.SessionLocal() as db:
        assert db.query(main.User).filter_by(role="admin", is_active=True).count() == 1


def test_change_role_and_area(fresh_db):
    with main.SessionLocal() as db:
        add_area(db, "ABY")
        add_area(db, "BED")
        add_user(db, "boss", "admin", None)
        add_user(db, "boss2", "admin", None)
        add_user(db, "emp", "employee", "ABY")
        h, h2, he = (login_headers(db, u) for u in ("boss", "boss2", "emp"))
        db.commit()
    c = TestClient(main.app)

    def change(who, role, area, headers=h):
        return c.post(f"/admin/users/{who}/role", headers=headers, json={"role": role, "assigned_cluster": area})

    assert change("emp", "organizer", None).status_code == 422  # needs an area
    assert change("emp", "boss", "ABY").status_code == 422
    assert change("emp", "employee", "XXX").status_code == 422
    assert change("boss", "employee", "ABY").status_code == 422  # not your own
    r = change("emp", "organizer", "bed")
    assert r.status_code == 200 and (r.json()["role"], r.json()["assigned_cluster"]) == ("organizer", "BED")
    assert c.get("/children/ABY0001", headers=he).status_code == 401  # signed out
    with main.SessionLocal() as db:
        db.add(main.Batch(batch_id="b1", area_code="BED", task_type="photo_verification", reporting_year=2026,
                          intake_method="folder", stage="Distributed", work_status="In Progress",
                          assigned_user_id="emp"))
        db.commit()
    r = change("emp", "employee", "ABY")
    assert r.status_code == 409 and "unfinished" in r.json()["detail"]
    assert change("boss2", "employee", "ABY").status_code == 200
    assert change("boss", "employee", "ABY", h2).status_code == 401
