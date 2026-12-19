"""One annual record per child per year (audit T3-1).

Stops with a readable message if the database already holds two records for the same child and
year; merge those by hand first (the message says how to list them).

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

SQL = """
DO $$
DECLARE n integer;
BEGIN
    SELECT count(*) INTO n FROM (
        SELECT 1 FROM public.annual_records GROUP BY child_id, reporting_year HAVING count(*) > 1) d;
    IF n > 0 THEN
        RAISE EXCEPTION '% child/year pairs have more than one annual record. List them with: SELECT child_id, '
            'reporting_year, count(*) FROM annual_records GROUP BY 1, 2 HAVING count(*) > 1', n;
    END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS uq_annual_child_year ON public.annual_records(child_id, reporting_year);
"""


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute(SQL)


def downgrade() -> None:
    raise NotImplementedError("Restore from a backup instead (see README).")
