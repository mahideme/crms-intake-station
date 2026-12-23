"""Import Excel: the admin's upload checks first, saves only when asked, and works with the API's own login."""

import os

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from test_import_excel import ACCOUNT_HEAD, CHILD_HEAD, query, workbook

import main
from conftest import app_role_url, apply_app_role
from crms import bank_crypto
from factories import add_user, login_headers

KEY = bank_crypto.new_key()
AREAS = {"A": [["REGION", "ZONE", "WOREDA", "AREA CODE"], ["OROMIA", "Z", "W", "EMC"]]}
ACCOUNTS = {"S": [ACCOUNT_HEAD, [1, "EMC1", "Abebe K", "Guardian", 1340012345678, "Main"],
                  [2, "EMC2", "Sara T", "Guardian", "12-34", "Main"],
                  [3, "EMC3", "Lily A", "G", "01300000000001", "M"]],
            "T": [ACCOUNT_HEAD, [1, "EMC3", "Lily A", "G", "01300000000002", "M"]]}
CHILDREN = {"EMC": [CHILD_HEAD, ["W", "K", "EMC1", "Abebe", "Kebede"], ["W", "K", "EMC4", "Hana", "Bekele"],
                    ["W", "K", "XYZ1", "Who", "Knows"]]}


@pytest.fixture
def send(fresh_db, tmp_path, monkeypatch):
    """Send a workbook as the admin, with the API signed in to the database as crms_app."""
    monkeypatch.setenv("CRMS_BANK_KEY", KEY)
    apply_app_role()
    with main.SessionLocal() as db:
        add_user(db, "boss", "admin", None)
        add_user(db, "org", "organizer", "EMC")
        heads = {u: login_headers(db, u) for u in ("boss", "org")}
        db.commit()
    engine = create_engine(app_role_url(), future=True)
    main.SessionLocal.configure(bind=engine)
    client = TestClient(main.app)

    def go(kind, sheets, save=True, who="boss", **data):
        body = sheets if isinstance(sheets, bytes) else open(workbook(tmp_path / "f.xlsx", sheets), "rb").read()
        return client.post(f"/admin/import/{kind}", headers=heads.get(who, {}), files={"file": ("f.xlsx", body)},
                           data={"save": str(save).lower(), **data})

    yield go
    main.SessionLocal.configure(bind=main.engine)
    engine.dispose()


def counts(reply):
    assert reply.status_code == 200, reply.text
    return {c["what"]: c["count"] for c in reply.json()["counts"]}


def test_check_saves_nothing_then_import_saves_everything(send):
    assert counts(send("areas", AREAS, save=False))["areas added"] == 1
    assert query("SELECT count(*) FROM region_areas") == [(0,)]
    assert query("SELECT count(*) FROM audit_logs WHERE action = 'EXCEL_IMPORT'") == [(0,)]
    assert send("areas", AREAS).json()["saved"] is True

    reply = send("accounts", ACCOUNTS)
    assert counts(reply)["bank numbers that look wrong (check them in Bank Check)"] == 1
    assert reply.json()["problems"] == ["EMC3: the account is not the same in S row 4 and T row 2"]
    assert "0130000" not in reply.text  # bank numbers are never sent back
    rows = query("SELECT child_id, current_number, current_number_enc, status FROM bank_accounts ORDER BY child_id")
    key = bank_crypto.load_key(KEY)
    assert [(c, plain, bank_crypto.decrypt(key, enc), s) for c, plain, enc, s in rows] == [
        ("EMC1", None, "01340012345678", "imported"), ("EMC2", None, "12-34", "needs_check")]
    assert counts(send("accounts", ACCOUNTS))["accounts updated"] == 2  # again: nothing doubled

    reply = send("children", CHILDREN, year="2026")
    assert counts(reply)["children added"] == 1 and counts(reply)["children updated"] == 1
    assert len(reply.json()["problems"]) == 1 and "XYZ is not in CRMS" in reply.json()["problems"][0]
    assert query("SELECT child_id FROM annual_records WHERE reporting_year = 2026 ORDER BY 1") == [("EMC1",), ("EMC4",)]
    assert query("SELECT count(DISTINCT actor_user_id), count(*) FROM audit_logs WHERE action = 'EXCEL_IMPORT'") == [
        (1, 4)]


def test_wrong_files_and_people_are_refused(send, monkeypatch):
    send("areas", AREAS)
    assert send("areas", AREAS, who="org").status_code == 403
    assert send("areas", AREAS, who="nobody").status_code == 401
    assert send("children", b"not excel", year="2026").status_code == 422
    assert send("children", CHILDREN).status_code == 422  # no year
    # Another kind of file must not be read as this one: English child files have ID CODE too.
    english = {"EMC": [["ID CODE", "NAME", "FATHER NAME"], ["EMC1", "Abebe", "Kebede"]]}
    assert "doesn't look like" in send("accounts", english).json()["detail"]
    assert send("children", ACCOUNTS, year="2026").status_code == 422
    monkeypatch.delenv("CRMS_BANK_KEY")
    assert send("accounts", ACCOUNTS).status_code == 503
    assert query("SELECT count(*) FROM children") == [(0,)]


def test_a_database_error_saves_nothing(send, monkeypatch):
    import psycopg

    from crms import excel_import

    send("areas", AREAS)

    def broken(*_a, **_k):
        raise psycopg.errors.UniqueViolation("no")

    monkeypatch.setattr(excel_import, "import_replacement_row", broken)
    reply = send("children", {**CHILDREN, "EMC Replace": [CHILD_HEAD, ["W", "K", "EMC1", "New", "Child"]]}, year="2026")
    assert reply.status_code == 409 and "nothing from it was saved" in reply.json()["detail"]
    assert query("SELECT count(*) FROM children") == [(0,)]


def test_screen_checks_before_it_imports(monkeypatch, tmp_path):
    pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFileDialog

    from crms_desktop.window import CRMSIntakeStationWindow
    from crms_service_client import SessionInfo

    monkeypatch.chdir(tmp_path)
    app = QApplication.instance() or QApplication([])
    win = CRMSIntakeStationWindow()
    monkeypatch.setattr(win, "on_check_health", lambda: None)
    win._on_login_ok(SessionInfo("t", "o", "org1", "Org", "organizer", "ABY"))
    assert not win.nav_buttons["Import Excel"].isVisibleTo(win)
    win._on_login_ok(SessionInfo("t", "a", "admin", "Admin", "admin", None))
    assert win.nav_buttons["Import Excel"].isVisibleTo(win)

    calls = []

    def fake(kind, name, data, year, save):
        calls.append((kind, name, data, year, save))
        return {"saved": save, "counts": [{"what": "children added", "count": 2}], "problems": ["EMC row 3: x"],
                "notes": []}

    monkeypatch.setattr(win.client, "import_excel", fake)
    monkeypatch.setattr(win.runner, "run", lambda fn, on_success, on_error: on_success(fn()))
    book = tmp_path / "kids.xlsx"
    openpyxl.Workbook().save(book)
    first = book.read_bytes()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(book), ""))
    assert not win.excel_import_btn.isEnabled() and not win.excel_year.isEnabled()
    win.excel_kind.setCurrentIndex(2)
    win.excel_year.setValue(2026)
    win.on_choose_excel()
    assert win.excel_import_btn.isEnabled() and win.excel_list.item(0).text() == "children added: 2"
    win.excel_year.setValue(2025)  # another year: check again
    assert not win.excel_import_btn.isEnabled() and win.excel_list.count() == 0
    win.on_choose_excel()
    book.write_bytes(b"changed after the check")
    win.on_import_excel()
    assert calls[-1] == ("children", "kids.xlsx", first, 2025, True)
    assert not win.excel_import_btn.isEnabled() and "is in CRMS" in win.excel_status.text()
    win._on_logout_ok()
    assert win.excel_list.count() == 0
    win.client.close()
    win.deleteLater()
    app.processEvents()
