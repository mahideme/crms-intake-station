"""Store times with their time zone and audit details as JSONB (audit T2-8, T2-3).

Every `timestamp without time zone` column in public becomes `timestamptz`. The app has always
written UTC (crms.db.utcnow), so existing values are read as UTC. audit_logs.details_json becomes
JSONB; any old row that is not valid JSON is kept as {"note": <old text>}.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

SQL = """
DO $$
DECLARE c record;
BEGIN
    FOR c IN
        SELECT table_name, column_name FROM information_schema.columns
        WHERE table_schema = 'public' AND data_type = 'timestamp without time zone'
    LOOP
        EXECUTE format('ALTER TABLE public.%I ALTER COLUMN %I TYPE timestamptz USING %I AT TIME ZONE ''UTC''',
                       c.table_name, c.column_name, c.column_name);
    END LOOP;
END $$;

ALTER TABLE public.audit_logs ALTER COLUMN details_json TYPE jsonb USING
    CASE WHEN details_json IS NULL THEN NULL
         WHEN pg_input_is_valid(details_json, 'jsonb') THEN details_json::jsonb
         ELSE jsonb_build_object('note', details_json) END;
"""


def upgrade() -> None:
    # Same route as 0001: '%' and '::' go to psycopg untouched.
    op.get_bind().connection.driver_connection.execute(SQL)


def downgrade() -> None:
    raise NotImplementedError("Restore from a backup instead (see README).")
