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


def test_schema_script_can_be_rerun(fresh_db):
    apply_schema()  # a second run on an existing database must not fail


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
