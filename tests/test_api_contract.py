"""The desktop's API client and the API agree on paths, methods and fields (audit T1-8, ARCH-03).

Every client method is called against a fake transport that records the request; each request
is then checked against the API's own OpenAPI document. Renaming a field or route on either side
fails here instead of in the field.
"""

import dataclasses
import json
import re

import httpx
import pytest

import main
from crms_service_client import CRMSServiceClient, SessionInfo

SPEC = main.app.openapi()
LOGIN_REPLY = {"session_token": "t", "user_id": "u", "username": "n", "full_name": "f", "role": "organizer",
               "assigned_cluster": None, "must_change_password": False}


def _resolve(schema):
    if "$ref" in schema:
        return SPEC["components"]["schemas"][schema["$ref"].split("/")[-1]]
    return schema


def _operation(method: str, path: str):
    for template, ops in SPEC["paths"].items():
        pattern = "^" + re.sub(r"\{[^}]+\}", "[^/]+", template) + "$"
        if re.match(pattern, path) and method.lower() in ops:
            return ops[method.lower()]
    return None


def _check(request: httpx.Request) -> list[str]:
    op = _operation(request.method, request.url.path)
    if op is None:
        return [f"{request.method} {request.url.path} is not an API route"]
    problems = []
    content = op.get("requestBody", {}).get("content", {})
    if "application/json" in content:
        schema = _resolve(content["application/json"]["schema"])
        body = json.loads(request.content or b"{}")
        props = set(schema.get("properties", {}))
        problems += [f"{request.url.path}: field '{k}' unknown to the API" for k in body if k not in props]
        problems += [f"{request.url.path}: required field '{k}' not sent"
                     for k in schema.get("required", []) if k not in body]
    elif "multipart/form-data" in content:
        schema = _resolve(content["multipart/form-data"]["schema"])
        sent = request.content.decode("latin-1")
        problems += [f"{request.url.path}: form field '{k}' not sent"
                     for k in schema.get("required", []) if f'name="{k}"' not in sent]
    for param in op.get("parameters", []):
        if param["in"] == "query" and param["name"] not in request.url.params and param.get("required"):
            problems.append(f"{request.url.path}: query '{param['name']}' not sent")
        if param["in"] == "header" and param.get("required") and param["name"] not in request.headers:
            problems.append(f"{request.url.path}: header '{param['name']}' not sent")
    for key in request.url.params:
        if key not in {p["name"] for p in op.get("parameters", []) if p["in"] == "query"}:
            problems.append(f"{request.url.path}: query '{key}' unknown to the API")
    return problems


@pytest.fixture
def client():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        reply = LOGIN_REPLY if request.url.path == "/session/login" else {}
        return httpx.Response(200, json=reply)

    c = CRMSServiceClient()
    c._client = httpx.Client(base_url="http://api", transport=httpx.MockTransport(handler))
    c.seen = seen
    return c


def test_every_client_call_matches_the_api(client, tmp_path):
    photo = tmp_path / "ABY1.jpg"
    photo.write_bytes(b"x")
    client.health()
    client.login("user", "pw")
    client.change_password("old", "new-password-1")
    client.lookup_child("ABY1")
    client.create_batch("ABY", "document_intake", 2026)
    client.upload_document("b1", photo, "child_photo")
    client.confirm_document("d1", child_id="ABY1")
    client.confirm_batch("b1")
    client.distribute_batch("b1", "u2")
    client.get_next_child("b1")
    client.get_preview_bytes("d1")
    client.finish_child("bc1", outcome="failed", failure_reason="blurred")
    client.verification_queue("ABY", 2026, state="failed")
    client.get_comparison("ABY1", 2026)
    client.record_verification("ABY1", 2026, "mismatch", "d1", note="different child")
    client.reupload_photo("ABY1", 2026, photo)
    client.bank_queue("ABY", status="needs_check")
    client.get_bank("ABY1")
    client.propose_bank("ABY1", "Guardian", "0130000000001", branch="Main")
    client.check_bank("ABY1", False, "2026-12-19T10:00:00+00:00", note="wrong digits")
    client.reveal_bank("ABY1", "payment list check")
    client.get_dashboard(2026, area_code="ABY")
    client.export_yearly(2026, "pdf")
    client.possible_duplicates("ABY")
    client.merge_children("ABY1", "ABY2", "same child entered twice")
    client.list_users()
    client.create_user("emp1", "Emp One", "employee", "ABY", "temp-pass-123")
    client.reset_user_password("u2", "temp-pass-456")
    client.set_user_active("u2", False)
    client.change_role("u2", "organizer", "ABY")
    client.backup_status()
    client.set_backup_folder("E:\\CRMS_Backups")
    client.run_backup()
    client.import_excel("children", "k.xlsx", b"x", 2026, save=False)
    client.list_areas()
    client.create_area("ABY", "Amhara", zone="North")
    client.set_area_active("ABY", False)
    client.list_batches("ABY", year=2026)
    client.area_employees("ABY")
    client.my_batches()
    client.logout()

    public = {n for n in dir(CRMSServiceClient) if not n.startswith("_") and callable(getattr(CRMSServiceClient, n))}
    assert len(client.seen) == len(public - {"close"}), "a client method is not covered by this test"
    problems = [p for r in client.seen for p in _check(r)]
    assert not problems, "\n".join(problems)


def test_login_reply_fills_every_session_field():
    schema = _resolve(_operation("POST", "/session/login")["responses"]["200"]["content"]["application/json"]["schema"])
    fields = {f.name for f in dataclasses.fields(SessionInfo)}
    assert fields <= set(schema["properties"]), fields - set(schema["properties"])
