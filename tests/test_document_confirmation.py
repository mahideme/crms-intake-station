"""Suggested matches are never bulk-confirmed (audit T0-3: DATA-02)."""

import pytest
from factories import add_area, add_batch, add_doc, add_user, login_headers
from fastapi.testclient import TestClient

import main


@pytest.fixture
def world(fresh_db):
    with main.SessionLocal() as db:
        aby = add_area(db, "ABY")
        bed = add_area(db, "BED")
        db.add_all(
            [
                main.Child(child_id="ABY0001", area_id=aby.id, full_name="A1"),
                main.Child(child_id="ABY0002", area_id=aby.id, full_name="A2"),
                main.Child(child_id="BED0001", area_id=bed.id, full_name="B1"),
            ]
        )
        add_user(db, "u-org-aby", "organizer", "ABY")
        add_user(db, "u-org-bed", "organizer", "BED")
        add_user(db, "u-emp-aby", "employee", "ABY")
        batch = add_batch(db, "ABY")
        good = add_doc(db, batch, "ABY0001")
        guess = add_doc(db, batch, "ABY0002")
        h = {
            "org_aby": login_headers(db, "u-org-aby"),
            "org_bed": login_headers(db, "u-org-bed"),
        }
        db.commit()
        yield {
            "client": TestClient(main.app),
            "h": h,
            "batch_id": batch.batch_id,
            "good": good.doc_id,
            "guess": guess.doc_id,
        }


def _status(doc_id):
    with main.SessionLocal() as db:
        return db.get(main.DocumentPhoto, doc_id).match_status


def _actions():
    with main.SessionLocal() as db:
        return [a.action for a in db.query(main.AuditLog).all()]


def test_batch_cannot_be_confirmed_with_only_suggestions_even_with_ack(world):
    r = world["client"].post(
        f"/batches/{world['batch_id']}/confirm",
        headers=world["h"]["org_aby"],
        json={"acknowledge_issues": True},
    )
    assert r.status_code == 422
    assert _status(world["good"]) == "suggested"
    assert _status(world["guess"]) == "suggested"


def test_ack_leaves_suggestions_unconfirmed(world):
    c = world["client"]
    r = c.post(f"/documents/{world['good']}/confirm", headers=world["h"]["org_aby"], json={})
    assert r.status_code == 200, r.text
    assert "DOC_CONFIRMED" in _actions()

    r = c.post(f"/batches/{world['batch_id']}/confirm", headers=world["h"]["org_aby"], json={})
    assert r.status_code == 422  # one is still unconfirmed and no acknowledgement

    r = c.post(
        f"/batches/{world['batch_id']}/confirm",
        headers=world["h"]["org_aby"],
        json={"acknowledge_issues": True},
    )
    assert r.status_code == 200, r.text
    assert r.json()["confirmed_docs"] == 1
    assert r.json()["unconfirmed_docs"] == 1
    assert _status(world["good"]) == "confirmed"
    assert _status(world["guess"]) == "suggested"


def test_distribute_only_hands_out_confirmed_children(world):
    c = world["client"]
    c.post(f"/documents/{world['good']}/confirm", headers=world["h"]["org_aby"], json={})
    c.post(
        f"/batches/{world['batch_id']}/confirm",
        headers=world["h"]["org_aby"],
        json={"acknowledge_issues": True},
    )
    r = c.post(
        f"/batches/{world['batch_id']}/distribute",
        headers=world["h"]["org_aby"],
        json={"employee_user_id": "u-emp-aby"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["child_count"] == 1
    with main.SessionLocal() as db:
        ids = [bc.child_id for bc in db.query(main.BatchChild).all()]
    assert ids == ["ABY0001"]


def test_confirm_can_correct_child_within_region(world):
    r = world["client"].post(
        f"/documents/{world['guess']}/confirm",
        headers=world["h"]["org_aby"],
        json={"child_id": "ABY0001"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["child_id"] == "ABY0001"
    with main.SessionLocal() as db:
        doc = db.get(main.DocumentPhoto, world["guess"])
        assert doc.standardized_filename.startswith("ABY0001_2026_")


def test_confirm_refuses_child_from_other_region(world):
    r = world["client"].post(
        f"/documents/{world['guess']}/confirm",
        headers=world["h"]["org_aby"],
        json={"child_id": "BED0001"},
    )
    assert r.status_code == 403
    assert _status(world["guess"]) == "suggested"


def test_other_region_organizer_cannot_confirm(world):
    r = world["client"].post(
        f"/documents/{world['good']}/confirm", headers=world["h"]["org_bed"], json={}
    )
    assert r.status_code == 403
    assert _status(world["good"]) == "suggested"


def test_cannot_confirm_document_after_batch_is_confirmed(world):
    c = world["client"]
    c.post(f"/documents/{world['good']}/confirm", headers=world["h"]["org_aby"], json={})
    c.post(
        f"/batches/{world['batch_id']}/confirm",
        headers=world["h"]["org_aby"],
        json={"acknowledge_issues": True},
    )
    r = c.post(f"/documents/{world['guess']}/confirm", headers=world["h"]["org_aby"], json={})
    assert r.status_code == 409


def test_client_defaults_to_no_acknowledgement():
    import inspect

    import crms_service_client

    sig = inspect.signature(crms_service_client.CRMSServiceClient.confirm_batch)
    assert sig.parameters["acknowledge_issues"].default is False
