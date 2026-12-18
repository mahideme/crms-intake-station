"""Region checks on employee work and late-photo matching (audit T0-1: SEC-01, SEC-02)."""

import secrets
import uuid
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import main


def _token(db, user_id):
    token = secrets.token_urlsafe(32)
    db.add(
        main.SessionRecord(
            session_token=main.hash_session_token(token),
            user_id=user_id,
            expires_at=datetime.utcnow() + timedelta(hours=1),
        )
    )
    return token


@pytest.fixture
def world(fresh_db):
    """Two areas (ABY, BED), one child in each, an organizer and an employee per area,
    and one ABY batch distributed to the ABY employee with one pending child."""
    with main.SessionLocal() as db:
        aby = main.RegionArea(macro_region="TEST", area_code="ABY", is_active=True)
        bed = main.RegionArea(macro_region="TEST", area_code="BED", is_active=True)
        db.add_all([aby, bed])
        db.flush()
        db.add_all(
            [
                main.Child(child_id="ABY0001", area_id=aby.id, full_name="Child A"),
                main.Child(child_id="BED0001", area_id=bed.id, full_name="Child B"),
            ]
        )
        users = {
            "org_aby": main.User(
                user_id="u-org-aby", username="org_aby", full_name="Org ABY", role="organizer", assigned_cluster="ABY"
            ),
            "emp_aby": main.User(
                user_id="u-emp-aby", username="emp_aby", full_name="Emp ABY", role="employee", assigned_cluster="ABY"
            ),
            "emp_bed": main.User(
                user_id="u-emp-bed", username="emp_bed", full_name="Emp BED", role="employee", assigned_cluster="BED"
            ),
        }
        db.add_all(users.values())
        db.flush()
        batch = main.Batch(
            batch_id=str(uuid.uuid4()),
            area_code="ABY",
            task_type="photo_verification",
            reporting_year=2026,
            intake_method="folder",
            stage="Distributed",
            work_status="Not Started",
            assigned_user_id="u-emp-aby",
        )
        db.add(batch)
        db.flush()
        item = main.BatchChild(
            batch_child_id=str(uuid.uuid4()),
            batch_id=batch.batch_id,
            child_id="ABY0001",
            sort_order=1,
            work_state="Pending",
        )
        photo = main.UnmatchedPhoto(
            id=str(uuid.uuid4()),
            original_filename="unknown.jpg",
            storage_path="/nowhere/unknown.jpg",
            area_code="ABY",
            reporting_year=2026,
            is_resolved=False,
        )
        db.add_all([item, photo])
        tokens = {name: _token(db, u.user_id) for name, u in users.items()}
        db.commit()
        yield {
            "client": TestClient(main.app),
            "auth": {name: {"Authorization": f"Bearer {t}"} for name, t in tokens.items()},
            "item_id": item.batch_child_id,
            "photo_id": photo.id,
        }


def _audit_actions():
    with main.SessionLocal() as db:
        return [a.action for a in db.query(main.AuditLog).all()]


# --- SEC-01: finish_child -------------------------------------------------

def test_other_region_employee_cannot_finish_child(world):
    r = world["client"].post(
        f"/employee/batch-children/{world['item_id']}/finish",
        headers=world["auth"]["emp_bed"],
        json={"outcome": "failed", "failure_reason": "blurry"},
    )
    assert r.status_code == 403
    with main.SessionLocal() as db:
        item = db.get(main.BatchChild, world["item_id"])
        assert item.work_state == "Pending"


def test_assigned_employee_can_finish_child(world):
    r = world["client"].post(
        f"/employee/batch-children/{world['item_id']}/finish",
        headers=world["auth"]["emp_aby"],
        json={"outcome": "done"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["work_state"] == "Done"


def test_employee_with_active_coverage_can_finish_child(world):
    with main.SessionLocal() as db:
        db.add(
            main.RegionCoverage(
                coverage_id=str(uuid.uuid4()),
                user_id="u-emp-bed",
                area_code="ABY",
                starts_on=date.today() - timedelta(days=1),
                ends_on=date.today() + timedelta(days=1),
            )
        )
        db.commit()
    r = world["client"].post(
        f"/employee/batch-children/{world['item_id']}/finish",
        headers=world["auth"]["emp_bed"],
        json={"outcome": "done"},
    )
    assert r.status_code == 200, r.text


def test_cannot_finish_child_of_batch_that_is_not_distributed(world):
    with main.SessionLocal() as db:
        item = db.get(main.BatchChild, world["item_id"])
        batch = db.get(main.Batch, item.batch_id)
        batch.stage = "Confirmed"
        batch.work_status = None
        db.commit()
    r = world["client"].post(
        f"/employee/batch-children/{world['item_id']}/finish",
        headers=world["auth"]["emp_aby"],
        json={"outcome": "done"},
    )
    assert r.status_code == 422


# --- SEC-02: match unmatched photo ---------------------------------------

def test_photo_cannot_be_matched_to_child_in_other_region(world):
    r = world["client"].post(
        f"/unmatched-photos/{world['photo_id']}/match",
        headers=world["auth"]["org_aby"],
        json={"child_id": "BED0001"},
    )
    assert r.status_code == 403
    with main.SessionLocal() as db:
        photo = db.get(main.UnmatchedPhoto, world["photo_id"])
        assert photo.matched_child_id is None
        assert photo.is_resolved is False
    assert "LATE_PHOTO_MATCH_DENIED" in _audit_actions()


def test_photo_can_be_matched_to_child_in_same_region(world):
    r = world["client"].post(
        f"/unmatched-photos/{world['photo_id']}/match",
        headers=world["auth"]["org_aby"],
        json={"child_id": "ABY0001"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["matched_child_id"] == "ABY0001"
