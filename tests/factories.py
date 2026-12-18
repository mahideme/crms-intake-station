"""Small helpers to put test rows in the database and log users in."""

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta

import main


def add_area(db, code):
    area = main.RegionArea(macro_region="TEST", area_code=code, is_active=True)
    db.add(area)
    db.flush()
    return area


def add_user(db, user_id, role, area_code):
    user = main.User(
        user_id=user_id,
        username=user_id,
        full_name=user_id,
        role=role,
        assigned_cluster=area_code,
        is_active=True,
    )
    db.add(user)
    db.flush()
    return user


def login_headers(db, user_id):
    token = secrets.token_urlsafe(32)
    db.add(
        main.SessionRecord(
            session_token=main.hash_session_token(token),
            user_id=user_id,
            expires_at=datetime.utcnow() + timedelta(hours=1),
        )
    )
    return {"Authorization": f"Bearer {token}"}


def add_batch(db, area_code, stage="Draft", **kw):
    batch = main.Batch(
        batch_id=str(uuid.uuid4()),
        area_code=area_code,
        task_type="photo_verification",
        reporting_year=2026,
        intake_method="folder",
        stage=stage,
        **kw,
    )
    db.add(batch)
    db.flush()
    return batch


def add_doc(db, batch, child_id, match_status="suggested", storage_path=None, content=b"photo"):
    doc_id = str(uuid.uuid4())
    if storage_path is None:
        path = main.ORIGINALS_DIR / f"{doc_id}.jpg"
        path.write_bytes(content)
        storage_path = str(path)
    doc = main.DocumentPhoto(
        doc_id=doc_id,
        child_id=child_id,
        reporting_year=batch.reporting_year,
        doc_type="photo_verification",
        original_filename="x.jpg",
        standardized_filename=f"{child_id}_{batch.reporting_year}_photo_verification_{doc_id[:8]}.jpg",
        storage_path=storage_path,
        batch_id=batch.batch_id,
        match_status=match_status,
        sha256_hash=hashlib.sha256(content).hexdigest(),
    )
    db.add(doc)
    db.flush()
    return doc
