"""Upkeep without commands: settings edits, the read-only backup login, backup state for the Dashboard."""

import json
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient
from maintenance import database_is_current

import crms.routes.session
import main
from crms_desktop import first_run
from crms_desktop.views.dashboard import backup_text
from tests.conftest import TEST_DB_URL, libpq_url


def test_set_env_value_changes_one_line_and_keeps_the_rest(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# comment\nDATABASE_URL=x\nCRMS_BACKUP_DEST=old\nCRMS_BANK_KEY=k\n")
    first_run.set_env_value("CRMS_BACKUP_DEST", r"E:\CRMS_Backups", env)
    first_run.set_env_value("CRMS_NEW", "1", env)
    assert env.read_text().splitlines() == ["# comment", "DATABASE_URL=x", r"CRMS_BACKUP_DEST=E:\CRMS_Backups",
                                            "CRMS_BANK_KEY=k", "CRMS_NEW=1"]


def test_backup_login_reads_everything_and_writes_nothing(fresh_db):
    first_run.create_backup_login(TEST_DB_URL, "backup-test-only")
    first_run.create_backup_login(TEST_DB_URL, "backup-test-only")  # running setup again is fine
    from sqlalchemy.engine import make_url

    url = make_url(TEST_DB_URL).set(username="crms_backup", password="backup-test-only")
    with psycopg.connect(libpq_url(url.render_as_string(hide_password=False))) as conn:
        conn.execute("SELECT count(*) FROM audit_logs").fetchone()
        conn.execute("SELECT current_number FROM bank_accounts").fetchall()  # crms_app may not; pg_dump must
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM audit_logs")


def test_health_reports_the_last_backup(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setattr(crms.routes.session, "LOG_DIR", tmp_path)
    c = TestClient(main.app)
    assert c.get("/health").json()["backup"]["set_up"] is False
    (tmp_path / "last-backup.json").write_text(json.dumps(
        {"ok": True, "last_ok": "2026-12-20T23:00:05+00:00", "message": "Backup made and checked."}))
    assert c.get("/health").json()["backup"] == {"set_up": True, "ok": True, "last_ok": "2026-12-20T23:00:05+00:00",
                                                 "message": "Backup made and checked."}


def test_dashboard_backup_line_warns_when_old_or_missing():
    now = datetime(2026, 12, 21, 9, tzinfo=timezone.utc)
    assert backup_text(None, now)[1] is True
    assert backup_text({"set_up": True, "ok": True, "last_ok": (now - timedelta(hours=10)).isoformat()}, now) == (
        "Last good backup: today.", False)
    text, warn = backup_text({"set_up": True, "ok": False, "message": "The backup failed.",
                              "last_ok": (now - timedelta(days=3)).isoformat()}, now)
    assert warn and text.startswith("Last good backup: 3 days ago.")


def test_database_built_before_alembic_counts_as_not_current(fresh_db):
    assert database_is_current(TEST_DB_URL) is True
    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:
        conn.execute("DROP TABLE alembic_version")
    assert database_is_current(TEST_DB_URL) is False  # asks for the password and upgrades, no crash
