import os
import tempfile
from pathlib import Path

import httpx
from dotenv import load_dotenv
from PIL import Image
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

load_dotenv()

BASE_URL = "http://127.0.0.1:8000"
DB_URL = os.environ.get(
    "CRMS_DATABASE_URL",
    os.environ["DATABASE_URL"],
)

engine = create_engine(DB_URL, future=True)

with Session(engine) as s:
    child_row = s.execute(
        text(
            """
            SELECT c.child_id, r.area_code
            FROM children c
            JOIN region_areas r ON c.area_id = r.id
            WHERE c.child_id = 'CHTEST001'
            LIMIT 1
            """
        )
    ).first()

assert child_row, "No child found in children table; insert one test child in pgAdmin first."
child_id, area_code = child_row

img_path = Path(tempfile.gettempdir()) / f"{child_id}_test.jpg"
Image.new("RGB", (400, 300), color="blue").save(img_path, format="JPEG")

with httpx.Client(base_url=BASE_URL, timeout=15.0) as client:
    r = client.post(
        "/session/login",
        json={"username": os.getenv("CRMS_DEFAULT_USER", ""), "password": os.getenv("CRMS_DEFAULT_PASS", "")},
    )
    r.raise_for_status()
    org_headers = {"Authorization": f"Bearer {r.json()['session_token']}"}

    b = client.post(
        "/batches",
        headers=org_headers,
        json={
            "area_code": area_code,
            "task_type": "photo_verification",
            "reporting_year": 2026,
            "intake_method": "folder",
        },
    )
    b.raise_for_status()
    batch_id = b.json()["batch_id"]

    with img_path.open("rb") as f:
        u = client.post(
            f"/batches/{batch_id}/documents",
            headers={**org_headers, "Idempotency-Key": f"idem-{batch_id}"},
            data={"doc_type": "photo_verification"},
            files={"file": (img_path.name, f, "image/jpeg")},
        )
    u.raise_for_status()
    upload_data = u.json()
    doc_id = upload_data.get("doc_id")

    if doc_id:
        cd = client.post(f"/documents/{doc_id}/confirm", headers=org_headers, json={})
        cd.raise_for_status()

    c = client.post(
        f"/batches/{batch_id}/confirm",
        headers=org_headers,
        json={"acknowledge_issues": False},
    )
    c.raise_for_status()

    d = client.post(
        f"/batches/{batch_id}/distribute",
        headers=org_headers,
        json={"employee_user_id": "usr-emp-1"},
    )
    d.raise_for_status()

    e_login = client.post(
        "/session/login",
        json={"username": os.getenv("SMOKE_EMP_USER", ""), "password": os.getenv("SMOKE_EMP_PASS", "")},
    )
    e_login.raise_for_status()
    emp_headers = {"Authorization": f"Bearer {e_login.json()['session_token']}"}

    nxt = client.get(f"/employee/batches/{batch_id}/next-child", headers=emp_headers)
    nxt.raise_for_status()
    nxt_data = nxt.json()

    if doc_id:
        p = client.get(f"/files/{doc_id}/preview", params={"size": 240}, headers=emp_headers)
        p.raise_for_status()

    if nxt_data.get("batch_child_id"):
        fin = client.post(
            f"/employee/batch-children/{nxt_data['batch_child_id']}/finish",
            headers=emp_headers,
            json={"outcome": "done"},
        )
        fin.raise_for_status()

    print("WORKFLOW_OK", {"batch_id": batch_id, "upload": upload_data, "next_child": nxt_data})
