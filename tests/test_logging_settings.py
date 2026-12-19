"""T2-4 request log with request IDs; T2-8 clear stop when settings are wrong."""

import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

import main
from conftest import REPO_ROOT


def test_every_response_has_a_request_id_that_is_in_the_log(fresh_db):
    client = TestClient(main.app)
    given = client.get("/health", headers={"X-Request-ID": "desk-42"})
    made = client.get("/health", headers={"X-Request-ID": "bad id\nwith newline"})
    assert given.headers["X-Request-ID"] == "desk-42"
    assert made.headers["X-Request-ID"] != "bad id\nwith newline" and len(made.headers["X-Request-ID"]) == 32
    for h in main.log.handlers:
        h.flush()
    lines = [json.loads(x) for x in (main.LOG_DIR / "crms-api.log").read_text(encoding="utf-8").splitlines()]
    mine = [x for x in lines if x.get("request_id") == "desk-42"]
    assert mine and mine[-1]["path"] == "/health" and mine[-1]["status"] == given.status_code


def _start_api(env_changes):
    env = {**os.environ, **env_changes}
    return subprocess.run([sys.executable, "-c", "import main"], cwd=REPO_ROOT, env=env,
                          capture_output=True, text=True)


def test_api_refuses_to_start_without_database_url(tmp_path):
    # Empty, not removed: load_dotenv never overrides a variable that is set, so a local .env can't interfere.
    r = _start_api({"CRMS_DATABASE_URL": "", "DATABASE_URL": "", "CRMS_STORAGE_ROOT": str(tmp_path)})
    assert r.returncode != 0 and "DATABASE_URL is not set" in r.stderr


def test_api_refuses_to_start_when_storage_is_not_writable(tmp_path):
    blocker = Path(tmp_path) / "not_a_folder"
    blocker.write_text("x")  # a file where the storage folder should be
    r = _start_api({"CRMS_STORAGE_ROOT": str(blocker)})
    assert r.returncode != 0 and "Cannot write to" in r.stderr
