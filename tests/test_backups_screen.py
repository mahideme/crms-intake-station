"""Backups in Settings: the folder, "Back up now", and what a server without its own .env says."""

import json
import os
import shutil
import time

import pytest
from fastapi.testclient import TestClient

import crms.routes.backups as backups
import crms.routes.session
import main
from crms.config import DATABASE_URL
from crms_desktop import first_run
from tests.conftest import TEST_DB_URL
from tests.factories import add_user, login_headers


@pytest.fixture
def admin(fresh_db, tmp_path, monkeypatch):
    env = tmp_path / ".env"
    monkeypatch.setattr(first_run, "ENV_PATH", env)
    monkeypatch.setattr(crms.routes.session, "LOG_DIR", tmp_path)
    monkeypatch.setattr(backups, "_running", None)
    with main.SessionLocal() as db:
        add_user(db, "boss", "admin", None)
        headers = login_headers(db, "boss")
        db.commit()
    client = TestClient(main.app)
    client.headers.update(headers)
    return client, env


def installed(env):
    env.write_text(f"DATABASE_URL={DATABASE_URL}\nCRMS_BANK_KEY=k\nCRMS_BACKUP_DATABASE_URL={TEST_DB_URL}\n")


def test_another_copys_settings_are_never_changed(admin, tmp_path):
    client, env = admin
    assert client.get("/admin/backup").json()["available"] is False  # Try CRMS: no .env
    env.write_text("DATABASE_URL=postgresql+psycopg://other@127.0.0.1/other\nCRMS_BACKUP_DATABASE_URL=x\n")
    before = env.read_text()
    assert client.post("/admin/backup/folder", json={"folder": str(tmp_path / "b")}).status_code == 409
    assert client.post("/admin/backup/run").status_code == 409
    assert env.read_text() == before


def test_folder_is_checked_then_kept(admin, tmp_path):
    client, env = admin
    installed(env)

    def save(folder):
        return client.post("/admin/backup/folder", json={"folder": str(folder)}).status_code

    assert client.post("/admin/backup/run").status_code == 409  # no folder yet
    (tmp_path / "file").write_text("x")
    for bad in ("relative", main.STORAGE_ROOT / "in", tmp_path / "file" / "sub", "/a\nCRMS_BANK_KEY=stolen", "/a #b"):
        assert save(bad) == 422, bad
    folder = tmp_path / "my backups"
    assert save(folder) == 200 and folder.is_dir() and not list(folder.iterdir())
    assert client.get("/admin/backup").json()["folder"] == str(folder)
    assert "CRMS_BANK_KEY=k" in env.read_text().splitlines()


def test_only_one_backup_at_a_time(admin, tmp_path, monkeypatch):
    client, env = admin
    installed(env)
    client.post("/admin/backup/folder", json={"folder": str(tmp_path / "b")})

    class Running:
        started = 0

        def __init__(self, *a, **k):
            Running.started += 1

        def poll(self):
            return None

    monkeypatch.setattr(backups.subprocess, "Popen", Running)
    monkeypatch.setattr(first_run, "APP_ROOT", tmp_path)
    assert client.post("/admin/backup/run").json()["running"] is True
    assert client.post("/admin/backup/run").status_code == 409 and Running.started == 1


@pytest.mark.skipif(not shutil.which("pg_dump"), reason="needs pg_dump")
def test_backup_program_records_success_and_a_crash(admin, tmp_path, monkeypatch):
    import maintenance

    import crms_backup

    _, env = admin
    installed(env)
    (main.STORAGE_ROOT / "originals").mkdir(parents=True, exist_ok=True)
    first_run.set_env_value("CRMS_BACKUP_DEST", str(tmp_path), env)
    first_run.set_env_value("CRMS_STORAGE_ROOT", str(main.STORAGE_ROOT), env)
    first_run.set_env_value("CRMS_LOG_DIR", str(tmp_path / "l"), env)
    monkeypatch.setattr(maintenance, "ENV_PATH", env)
    monkeypatch.setattr(os, "environ", os.environ.copy())  # maintenance loads .env into it
    assert maintenance.backup() == 0
    monkeypatch.setattr(crms_backup, "main", lambda _a: (_ for _ in ()).throw(OSError("disk full")))
    time.sleep(0.01)
    assert maintenance.backup() == 1
    record = json.loads((tmp_path / "l" / "last-backup.json").read_text())
    assert record["ok"] is False and record["last_ok"] and record["last_ok"] < record["time"]


def test_settings_shows_backups_to_admins_only(monkeypatch, tmp_path):
    pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from crms_desktop.window import CRMSIntakeStationWindow
    from crms_service_client import SessionInfo

    monkeypatch.chdir(tmp_path)
    app = QApplication.instance() or QApplication([])
    win = CRMSIntakeStationWindow()
    monkeypatch.setattr(win, "on_check_health", lambda: None)
    win._on_login_ok(SessionInfo("t", "o", "org1", "Org", "organizer", "ABY"))
    assert not win.backup_box.isVisibleTo(win.pages["Settings"])
    win._on_login_ok(SessionInfo("t", "a", "admin", "Admin", "admin", None))
    assert win.backup_box.isVisibleTo(win.pages["Settings"])
    last = {"set_up": False}
    win._on_backup({"available": True, "folder": "", "running": False, "last": last})
    assert not win.backup_run_btn.isEnabled() and win.backup_save_btn.isEnabled()
    win._on_backup({"available": True, "folder": "/b", "running": True, "last": last})
    assert not win.backup_run_btn.isEnabled() and win._backup_timer.isActive()
    win._on_logout_ok()
    assert not win._backup_timer.isActive()
    win.client.close()
    win.deleteLater()
    app.processEvents()
