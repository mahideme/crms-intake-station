"""T3-5 dashboard and exports: scoped to the user's areas, stamped, bank masked, audited."""

import io
import uuid

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import main
from factories import add_area, add_user, login_headers


@pytest.fixture
def world(fresh_db):
    with main.SessionLocal() as db:
        a, b = add_area(db, "AAA"), add_area(db, "BBB")
        db.add_all([main.Child(child_id=c, area_id=area.id, full_name=f"Name {c}")
                    for c, area in (("AAA1", a), ("AAA2", a), ("AAA3", a), ("BBB1", b))])
        db.flush()
        for child, state in (("AAA1", "verified"), ("AAA2", "failed"), ("BBB1", "verified")):
            db.add(main.AnnualRecord(annual_id=str(uuid.uuid4()), child_id=child, reporting_year=2026,
                                     data_status=state))
        db.add(main.BankAccount(account_id="b1", child_id="AAA1", beneficiary_name="x", current_holder="Mother",
                                current_last4="4321", status="verified"))
        add_user(db, "org", "organizer", "AAA")
        add_user(db, "boss", "admin", "AAA")
        add_user(db, "emp", "employee", "AAA")
        h = {u: login_headers(db, u) for u in ("org", "boss", "emp")}
        db.commit()
    yield TestClient(main.app), h


def test_dashboard_counts_only_my_areas(world):
    api, h = world
    d = api.get("/dashboard?year=2026", headers=h["org"]).json()
    assert [a["area_code"] for r in d["regions"] for a in r["areas"]] == ["AAA"]
    assert d["totals"]["children"] == 3
    assert d["totals"]["years"] == {"verified": 1, "failed": 1, "no record": 1}
    assert d["totals"]["bank"] == {"verified": 1, "no account": 2}
    assert api.get("/dashboard?year=2026", headers=h["boss"]).json()["totals"]["children"] == 4
    assert api.get("/dashboard?year=2026&area_code=BBB", headers=h["org"]).status_code == 404
    assert api.get("/dashboard?year=2026", headers=h["emp"]).status_code == 403


def test_excel_export_is_stamped_masked_and_audited(world):
    api, h = world
    r = api.get("/exports/yearly.xlsx?year=2026", headers=h["org"])
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    ws = wb["Children"]
    assert ws["A1"].value.startswith("CONFIDENTIAL - CRMS export by org")
    rows = list(ws.iter_rows(min_row=3, values_only=True))
    assert [row[2] for row in rows] == ["AAA1", "AAA2", "AAA3"]
    assert rows[0][13] == "****4321" and rows[0][7] == "verified"
    assert ws.oddHeader.center.text.startswith("CONFIDENTIAL")
    with main.SessionLocal() as db:
        logs = db.query(main.AuditLog).filter_by(action="EXPORT_CREATED").all()
    assert len(logs) == 1 and logs[0].details_json["after"]["rows"] == 3
    assert logs[0].details_json["after"]["areas"] == ["AAA"]


def test_pdf_summary(world):
    api, h = world
    r = api.get("/exports/yearly.pdf?year=2026&area_code=AAA", headers=h["boss"])
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert api.get("/exports/yearly.pdf?year=2026", headers=h["emp"]).status_code == 403


def test_excel_keeps_formula_like_text_as_text(world):
    api, h = world
    with main.SessionLocal() as db:
        db.get(main.Child, "AAA3").full_name = "=HYPERLINK(\"x\")"
        db.commit()
    wb = load_workbook(io.BytesIO(api.get("/exports/yearly.xlsx?year=2026", headers=h["org"]).content))
    cell = wb["Children"]["D5"]
    assert cell.value == "=HYPERLINK(\"x\")" and cell.data_type == "s"
