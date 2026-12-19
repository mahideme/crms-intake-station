"""The setup script must build, on an empty database, the schema the API's models expect."""

from sqlalchemy import inspect

import main
from conftest import apply_schema


def test_schema_script_builds_every_orm_table_and_column(fresh_db):
    insp = inspect(main.engine)
    db_tables = set(insp.get_table_names(schema="public"))
    problems = []
    for table in main.Base.metadata.sorted_tables:
        if table.name not in db_tables:
            problems.append(f"missing table {table.name}")
            continue
        db_cols = {c["name"]: c for c in insp.get_columns(table.name, schema="public")}
        for col in table.columns:
            if col.name not in db_cols:
                problems.append(f"missing column {table.name}.{col.name}")
            elif not col.nullable and not col.primary_key and db_cols[col.name]["nullable"]:
                problems.append(f"{table.name}.{col.name} should be NOT NULL")
    assert not problems, "\n".join(problems)


# Left out of the model on purpose: plain-text bank numbers, closed to the API login (audit T3-4).
NOT_MAPPED = {("bank_accounts", "current_number"), ("bank_accounts", "proposed_number")}


def test_every_database_table_and_column_has_a_model(fresh_db):
    insp = inspect(main.engine)
    models = {t.name: {c.name for c in t.columns} for t in main.Base.metadata.sorted_tables}
    problems = []
    for name in insp.get_table_names(schema="public"):
        if name == "alembic_version":
            continue
        if name not in models:
            problems.append(f"table {name} has no model")
            continue
        problems += [f"{name}.{c['name']} has no model column"
                     for c in insp.get_columns(name, schema="public")
                     if c["name"] not in models[name] and (name, c["name"]) not in NOT_MAPPED]
    assert not problems, "\n".join(problems)


def test_schema_script_can_be_rerun(fresh_db):
    apply_schema()  # a second run on an existing database must not fail


def test_baseline_upgrades_a_database_made_before_alembic(fresh_db):
    """The live crms_db was built with migrate_crms.sql by hand and has no alembic_version yet."""
    import psycopg

    from conftest import SCHEMA_SQL, TEST_DB_URL, libpq_url

    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
        conn.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
        conn.execute("ALTER TABLE children DROP COLUMN sex")  # as on a repo-built database before 0001
    apply_schema()
    with psycopg.connect(libpq_url(TEST_DB_URL)) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() is not None
        cols = {r[0] for r in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'children'")}
    assert {"sex", "birth_date", "registration_date"} <= cols


def test_audit_log_is_append_only(fresh_db):
    import psycopg
    import pytest

    from conftest import TEST_DB_URL, libpq_url

    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:
        conn.execute(
            "INSERT INTO audit_logs (action, entity_type, entity_id) VALUES ('X', 'test', '1')"
        )
        for stmt in ("UPDATE audit_logs SET action = 'Y'", "DELETE FROM audit_logs", "TRUNCATE audit_logs"):
            with pytest.raises(psycopg.errors.RaiseException):
                conn.execute(stmt)


def test_0002_keeps_old_audit_text_and_reads_old_times_as_utc(fresh_db):
    """Rows written before 0002: plain-text details and naive UTC times survive the type change."""
    import datetime

    import psycopg
    from alembic import command
    from alembic.config import Config

    from conftest import REPO_ROOT, SCHEMA_SQL, TEST_DB_URL, libpq_url

    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
        conn.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
        conn.execute("INSERT INTO audit_logs (action, entity_type, entity_id, details_json, created_at) VALUES "
                     "('A', 't', '1', 'plain old text', '2026-01-02 03:04:05'), "
                     "('B', 't', '2', '{\"note\": \"json\"}', '2026-01-02 03:04:05'), "
                     "('C', 't', '3', NULL, '2026-01-02 03:04:05')")
    command.upgrade(Config(REPO_ROOT / "alembic.ini"), "head")
    with psycopg.connect(libpq_url(TEST_DB_URL)) as conn:
        rows = conn.execute("SELECT action, details_json, created_at FROM audit_logs ORDER BY action").fetchall()
        naive = conn.execute("SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' "
                             "AND data_type = 'timestamp without time zone'").fetchone()[0]
    assert [r[1] for r in rows] == [{"note": "plain old text"}, {"note": "json"}, None]
    utc = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
    assert all(r[2] == utc for r in rows)
    assert naive == 0
