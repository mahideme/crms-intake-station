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
    win.users_table.selectRow(0)
    assert win.users_active_btn.text() == "Activate" and win.users_reset_btn.isEnabled()
    win._on_logout_ok()
    assert not win.nav_buttons["Users"].isVisibleTo(win) and win.users_table.rowCount() == 0
    win.client.close()
    win.deleteLater()
    app.processEvents()
