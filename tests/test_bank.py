"""T3-4 bank verification: encrypted numbers, maker-checker, shared accounts, audited reveal."""

import os

import psycopg
import pytest
from fastapi.testclient import TestClient

import main
from conftest import TEST_DB_URL, app_role_url, apply_app_role, libpq_url
from crms import bank_crypto
from factories import add_area, add_user, login_headers

KEY = bank_crypto.new_key()


@pytest.fixture
def world(fresh_db, monkeypatch):
    monkeypatch.setenv("CRMS_BANK_KEY", KEY)
    with main.SessionLocal() as db:
        a, b = add_area(db, "AAA"), add_area(db, "BBB")
        db.add_all([main.Child(child_id=c, area_id=area.id, full_name=c)
                    for c, area in (("AAA1", a), ("AAA2", a), ("BBB1", b))])
        add_user(db, "org1", "organizer", "AAA")
        add_user(db, "org2", "organizer", "AAA")
        add_user(db, "boss", "admin", "AAA")
        add_user(db, "emp", "employee", "AAA")
        h = {u: login_headers(db, u) for u in ("org1", "org2", "boss", "emp")}
        db.commit()
    yield TestClient(main.app), h


def _sql(q, args=()):
    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:
        cur = conn.execute(q, args)
        return cur.fetchall() if cur.description else None


def _approve(api, child, number, headers):
    at = api.get(f"/bank/{child}", headers=headers).json()["proposed"]["at"]
    return api.post(f"/bank/{child}/check", json={"approve": True, "proposed_at": at, "number": number},
                    headers=headers)


def test_maker_checker_and_masking(world):
    api, h = world
    r = api.post("/bank/AAA1/proposal", json={"holder": "Guardian", "number": "0130 0000 00001"}, headers=h["org1"])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "pending_check" and r.json()["proposed"]["number"] == "****0001"
    assert "0130000000001" not in r.text
    seen = api.get("/bank/AAA1", headers=h["org2"]).json()["proposed"]
    with main.SessionLocal() as db:
        assert seen["by_name"] == db.get(main.User, "org1").full_name  # the checker sees who typed it
    at = r.json()["proposed"]["at"]
    ok = {"approve": True, "proposed_at": at, "number": "0130000000001"}
    assert api.post("/bank/AAA1/check", json=ok, headers=h["org1"]).status_code == 403
    no_note = {"approve": False, "proposed_at": at}
    assert api.post("/bank/AAA1/check", json=no_note, headers=h["org2"]).status_code == 422
    wrong = {**ok, "number": "0130000000007"}  # checker reads a different number in the bank book
    assert api.post("/bank/AAA1/check", json=wrong, headers=h["org2"]).status_code == 422
    stale = {**ok, "proposed_at": "2020-01-01T00:00:00+00:00"}
    assert api.post("/bank/AAA1/check", json=stale, headers=h["org2"]).status_code == 409
    r = api.post("/bank/AAA1/check", json=ok, headers=h["org2"])
    assert r.json()["status"] == "verified" and r.json()["number"] == "****0001" and r.json()["proposed"] is None
    assert api.post("/bank/AAA1/check", json=ok, headers=h["org2"]).status_code == 409
    # stored only encrypted, decryptable with the key
    enc, plain = _sql("SELECT current_number_enc, current_number FROM bank_accounts WHERE child_id = 'AAA1'")[0]
    assert plain is None and bank_crypto.decrypt(bank_crypto.load_key(KEY), enc) == "0130000000001"
    actions = [a for (a,) in _sql("SELECT action FROM audit_logs ORDER BY audit_id")]
    assert actions == ["BANK_CHANGE_PROPOSED", "BANK_CHANGE_APPROVED"]
    assert "0130000000001" not in str(_sql("SELECT details_json FROM audit_logs"))


def test_reject_shared_and_access(world):
    api, h = world
    for child in ("AAA1", "AAA2"):
        api.post(f"/bank/{child}/proposal", json={"holder": "Mother", "number": "01300000000099"}, headers=h["org1"])
        assert _approve(api, child, "01300000000099", h["org2"]).status_code == 200
    assert api.get("/bank/AAA1", headers=h["org1"]).json()["shared_with"] == ["AAA2"]
    q = api.get("/bank-queue", params={"area_code": "AAA", "status": "verified"}, headers=h["org1"]).json()
    assert [(x["child_id"], x["shared_by"]) for x in q] == [("AAA1", 1), ("AAA2", 1)]
    p = api.post("/bank/AAA2/proposal", json={"holder": "Mother", "number": "01300000000123"}, headers=h["org2"])
    r = api.post("/bank/AAA2/check", json={"approve": False, "note": "typo", "proposed_at": p.json()["proposed"]["at"]},
                 headers=h["org1"])
    assert r.json()["status"] == "change_rejected" and r.json()["number"] == "****0099"
    assert api.post("/bank/AAA1/proposal", json={"holder": "x", "number": "12ab"}, headers=h["org1"]).status_code == 422
    assert api.get("/bank/AAA1", headers=h["emp"]).status_code == 403
    assert api.get("/bank/BBB1", headers=h["org1"]).status_code == 404
    assert api.post("/bank/AAA1/reveal", json={"reason": "payment list"}, headers=h["org1"]).status_code == 403
    r = api.post("/bank/AAA1/reveal", json={"reason": "payment list"}, headers=h["boss"])
    assert r.json()["number"] == "01300000000099"
    assert _sql("SELECT details_json->>'note' FROM audit_logs WHERE action = 'BANK_NUMBER_REVEALED'") == [
        ("payment list",)]


def test_no_key_means_503(world, monkeypatch):
    api, h = world
    monkeypatch.delenv("CRMS_BANK_KEY")
    r = api.post("/bank/AAA1/proposal", json={"holder": "G", "number": "0130000000001"}, headers=h["org1"])
    assert r.status_code == 503


def test_encrypt_script_and_api_login_columns(world):
    _sql("INSERT INTO bank_accounts (account_id, child_id, beneficiary_name, current_number, status) "
         "VALUES ('a1', 'AAA1', 'AAA1', '01300000000555', 'imported')")
    with psycopg.connect(libpq_url(TEST_DB_URL)) as conn:
        assert bank_crypto.encrypt_plaintext(conn, bank_crypto.load_key(KEY)) == 1
        conn.commit()
    assert _sql("SELECT current_number, current_last4 FROM bank_accounts") == [(None, "0555")]
    apply_app_role()
    with psycopg.connect(app_role_url("postgresql"), autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT current_number FROM bank_accounts")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM bank_accounts")
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    with Session(create_engine(app_role_url())) as db:  # the ORM model reads only granted columns
        acc = db.execute(select(main.BankAccount)).scalar_one()
        acc.status = "needs_check"
        db.commit()


def test_boxes_are_emptied_for_the_next_child(monkeypatch, tmp_path):
    pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from crms_desktop.window import CRMSIntakeStationWindow

    monkeypatch.chdir(tmp_path)
    app = QApplication.instance() or QApplication([])
    win = CRMSIntakeStationWindow()
    monkeypatch.setattr(win.runner, "run", lambda **_kw: None)
    boxes = (win.bank_holder_edit, win.bank_number_edit, win.bank_branch_edit, win.bank_check_number_edit,
             win.bank_note_edit)

    def fill():
        for box in boxes:
            box.setText("typed")

    win._on_bank_queue([{"child_id": "AAA1"}, {"child_id": "AAA2"}])
    win.bank_list.setCurrentRow(0)
    fill()
    win.on_select_bank(win.bank_list.currentItem())  # the same child again, after an error: nothing is lost
    assert all(box.text() == "typed" for box in boxes)
    win._on_bank({"child_id": "AAA1", "proposed": {"number": "****0001", "by": "x-1", "by_name": "Sara T", "at": "t"}})
    assert "by Sara T" in win.bank_detail_label.text() and "x-1" not in win.bank_detail_label.text()
    win.bank_list.setCurrentRow(1)
    assert not any(box.text() for box in boxes)
    fill()
    win._on_bank_queue([{"child_id": "AAA1"}])  # what happens after Send for check
    assert not any(box.text() for box in boxes)
    win.client.close()
    win.deleteLater()
    app.processEvents()
