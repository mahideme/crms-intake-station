"""T3-1 annual records: one per child per year, carried forward, older or verified years read-only."""

import uuid
from datetime import date

import psycopg
import pytest
from fastapi.testclient import TestClient

import main
from conftest import TEST_DB_URL, libpq_url
from factories import add_area, add_user, login_headers

THIS = date.today().year


@pytest.fixture
def world(fresh_db):
    with main.SessionLocal() as db:
        aaa, bbb = add_area(db, "AAA"), add_area(db, "BBB")
        db.add_all([main.Child(child_id="AAA1", area_id=aaa.id, full_name="Child"),
                    main.Child(child_id="BBB1", area_id=bbb.id, full_name="Elsewhere")])
        db.flush()
        for year, age in ((THIS - 3, 7), (THIS - 1, 9)):
            db.add(main.AnnualRecord(annual_id=str(uuid.uuid4()), child_id="AAA1", reporting_year=year,
                                     child_age=age, school_name=f"School {year}", data_status="imported"))
        add_user(db, "emp", "employee", "AAA")
        h = login_headers(db, "emp")
        db.commit()
    yield TestClient(main.app), h


def test_new_year_is_carried_forward_from_the_latest_year(world):
    c, h = world
    r = c.post(f"/children/AAA1/years/{THIS}", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["school_name"] == f"School {THIS - 1}" and r.json()["child_age"] == 10
    assert r.json()["data_status"] == "imported" and r.json()["editable"]
    assert c.post(f"/children/AAA1/years/{THIS}", headers=h).status_code == 409
    assert c.post(f"/children/AAA1/years/{THIS + 1}", headers=h).status_code == 422
    years = [y["reporting_year"] for y in c.get("/children/AAA1/years", headers=h).json()]
    assert years == [THIS - 3, THIS - 1, THIS]


def test_edits_are_audited_and_old_or_verified_years_are_read_only(world):
    c, h = world
    r = c.patch(f"/children/AAA1/years/{THIS - 1}", json={"school_name": "New school"}, headers=h)
    assert r.status_code == 200 and r.json()["school_name"] == "New school" and r.json()["child_age"] == 9
    with main.SessionLocal() as db:
        log = db.query(main.AuditLog).filter_by(action="CHILD_YEAR_EDITED").one()
    assert log.details_json["before"] == {"school_name": f"School {THIS - 1}"}
    assert c.patch(f"/children/AAA1/years/{THIS - 3}", json={"remarks": "x"}, headers=h).status_code == 409
    with main.SessionLocal() as db:
        db.query(main.AnnualRecord).filter_by(reporting_year=THIS - 1).update({"data_status": "verified"})
        db.commit()
    assert c.patch(f"/children/AAA1/years/{THIS - 1}", json={"remarks": "x"}, headers=h).status_code == 409
    c.post(f"/children/AAA1/years/{THIS}", headers=h)
    long = c.patch(f"/children/AAA1/years/{THIS}", json={"school_name": "x" * 151}, headers=h)
    assert long.status_code == 422


def test_other_regions_are_hidden(world):
    c, h = world
    assert c.get("/children/BBB1/years", headers=h).status_code == 404
    assert c.post(f"/children/BBB1/years/{THIS}", headers=h).status_code == 404


def test_database_allows_one_record_per_child_year(world):
    with psycopg.connect(libpq_url(TEST_DB_URL)) as conn, pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("INSERT INTO annual_records (annual_id, child_id, reporting_year) VALUES ('x', 'AAA1', %s)",
                     (THIS - 1,))
