"""The API's database role can do its work and nothing more (audit T0-7: SEC-06)."""

import io

import psycopg
import pytest
from conftest import app_role_url, apply_app_role
from factories import add_area, add_user
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine

import main


@pytest.fixture
def app_conn(fresh_db):
    apply_app_role()
    apply_app_role()  # re-running the script must be safe
    with psycopg.connect(app_role_url("postgresql"), autocommit=True) as conn:
        yield conn


@pytest.mark.parametrize(
    "stmt",
    [
        "TRUNCATE audit_logs",
        "TRUNCATE children",
        "DROP TABLE children",
        "ALTER TABLE children ADD COLUMN x INT",
        "CREATE TABLE evil (id INT)",
        "UPDATE audit_logs SET action = 'x'",
        "DELETE FROM audit_logs",
    ],
)
def test_app_role_cannot_change_schema_or_audit_log(app_conn, stmt):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute(stmt)


def test_app_role_can_insert_and_read_audit_log(app_conn):
    app_conn.execute("INSERT INTO audit_logs (action, entity_type, entity_id) VALUES ('X', 't', '1')")
    assert app_conn.execute("SELECT count(*) FROM audit_logs").fetchone()[0] == 1


def test_whole_workflow_runs_as_app_role(fresh_db):
    apply_app_role()
    with main.SessionLocal() as db:
        aby = add_area(db, "ABY")
        db.add(main.Child(child_id="ABY0001", area_id=aby.id, full_name="Child A"))
        org = add_user(db, "u-org", "organizer", "ABY")
        emp = add_user(db, "u-emp", "employee", "ABY")
        org.password_hash = main.hash_password("org-pass")
        emp.password_hash = main.hash_password("emp-pass")
        db.commit()

    app_engine = create_engine(app_role_url(), future=True)
    main.SessionLocal.configure(bind=app_engine)
    try:
        c = TestClient(main.app)

        def login(user, pw):
            r = c.post("/session/login", json={"username": user, "password": pw})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['session_token']}"}

        oh = login("u-org", "org-pass")
        r = c.post(
            "/batches",
            headers=oh,
            json={
                "area_code": "ABY",
                "task_type": "photo_verification",
                "reporting_year": 2026,
                "intake_method": "folder",
            },
        )
        assert r.status_code == 200, r.text
        batch_id = r.json()["batch_id"]

        buf = io.BytesIO()
        Image.new("RGB", (20, 20)).save(buf, format="JPEG")
        buf.seek(0)
        r = c.post(
            f"/batches/{batch_id}/documents",
            headers=oh,
            data={"doc_type": "photo_verification"},
            files={"file": ("ABY0001_x.jpg", buf, "image/jpeg")},
        )
        assert r.status_code == 200, r.text
        doc_id = r.json()["doc_id"]

        assert c.post(f"/documents/{doc_id}/confirm", headers=oh, json={}).status_code == 200
        assert c.post(f"/batches/{batch_id}/confirm", headers=oh, json={}).status_code == 200
        r = c.post(f"/batches/{batch_id}/distribute", headers=oh, json={"employee_user_id": "u-emp"})
        assert r.status_code == 200, r.text

        eh = login("u-emp", "emp-pass")
        r = c.get(f"/employee/batches/{batch_id}/next-child", headers=eh)
        assert r.status_code == 200, r.text
        item = r.json()["batch_child_id"]
        r = c.post(f"/employee/batch-children/{item}/finish", headers=eh, json={"outcome": "done"})
        assert r.status_code == 200, r.text
        assert c.post("/session/logout", headers=eh).status_code == 200
    finally:
        main.SessionLocal.configure(bind=main.engine)
        app_engine.dispose()
