"""Test setup.

These tests need a throwaway PostgreSQL database. Point CRMS_TEST_DATABASE_URL
at an EMPTY database you don't mind wiping, for example:

    CRMS_TEST_DATABASE_URL=postgresql+psycopg://postgres:pw@127.0.0.1:5432/crms_test

Every test drops and rebuilds the public schema of that database with
`alembic upgrade head`. Never point it at the real crms_db.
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
os.environ["CRMS_MIGRATE_DATABASE_URL"] = TEST_DB_URL
os.environ["CRMS_STORAGE_ROOT"] = tempfile.mkdtemp(prefix="crms_test_storage_")

import psycopg  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_SQL = REPO_ROOT / "migrate_crms.sql"
APP_ROLE_SQL = REPO_ROOT / "create_app_role.sql"
APP_ROLE_TEST_PASSWORD = "crms-app-test-only"


def libpq_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def apply_schema() -> None:
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config(str(REPO_ROOT / "alembic.ini")), "head")


def reset_database() -> None:
    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    apply_schema()


@pytest.fixture
def fresh_db():
    reset_database()
    yield


def apply_app_role() -> None:
    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:
        conn.execute(APP_ROLE_SQL.read_text(encoding="utf-8"))
        conn.execute(f"ALTER ROLE crms_app PASSWORD '{APP_ROLE_TEST_PASSWORD}'")


def app_role_url(driver: str = "postgresql+psycopg") -> str:
    """TEST_DB_URL with the user and password swapped for crms_app."""
    from sqlalchemy.engine import make_url

    url = make_url(TEST_DB_URL).set(
        drivername=driver, username="crms_app", password=APP_ROLE_TEST_PASSWORD
    )
    return url.render_as_string(hide_password=False)
