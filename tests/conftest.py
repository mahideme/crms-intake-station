"""Test setup.

These tests need a throwaway PostgreSQL database. Point CRMS_TEST_DATABASE_URL
at an EMPTY database you don't mind wiping, for example:

    CRMS_TEST_DATABASE_URL=postgresql+psycopg://postgres:pw@127.0.0.1:5432/crms_test

Every test drops and rebuilds the public schema of that database with
migrate_crms.sql. Never point it at the real crms_db.
"""

import os
import tempfile
from pathlib import Path

import pytest

TEST_DB_URL = os.environ.get("CRMS_TEST_DATABASE_URL")
if not TEST_DB_URL:
    pytest.skip("CRMS_TEST_DATABASE_URL is not set", allow_module_level=True)

# main.py reads these at import time, so set them before importing it.
os.environ["CRMS_DATABASE_URL"] = TEST_DB_URL
os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ["CRMS_STORAGE_ROOT"] = tempfile.mkdtemp(prefix="crms_test_storage_")

import psycopg  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_SQL = REPO_ROOT / "migrate_crms.sql"


def libpq_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def apply_schema() -> None:
    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:
        conn.execute(SCHEMA_SQL.read_text(encoding="utf-8"))


def reset_database() -> None:
    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    apply_schema()


@pytest.fixture
def fresh_db():
    reset_database()
    yield
