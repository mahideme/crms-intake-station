"""Child transfers keep their history, and child-year states are checked (audit T1-4, T1-5).

- Every foreign key to children(child_id) becomes ON UPDATE CASCADE, so a transfer can change
  the visible Child ID in one statement and every record follows it.
- child_codes keeps each Child ID a child had before, with when, why and who.
- annual_records.data_status may only hold the states in crms/child_year.py. NOT VALID: rows
  already in the live database are not checked, new and changed rows are.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

SQL = """
DO $$
DECLARE fk record;
BEGIN
    FOR fk IN
        SELECT c.conname, c.conrelid::regclass AS tbl, a.attname AS col
        FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
        WHERE c.contype = 'f' AND c.confrelid = 'public.children'::regclass
    LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', fk.tbl, fk.conname);
        EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I FOREIGN KEY (%I) REFERENCES public.children(child_id) '
                       'ON UPDATE CASCADE', fk.tbl, fk.conname, fk.col);
    END LOOP;
END $$;

CREATE TABLE IF NOT EXISTS public.child_codes (
    code_id BIGSERIAL PRIMARY KEY,
    child_id VARCHAR(30) NOT NULL REFERENCES public.children(child_id) ON UPDATE CASCADE,
    old_code VARCHAR(30) NOT NULL UNIQUE,
    old_area_code VARCHAR(20) NOT NULL,
    retired_at timestamptz NOT NULL DEFAULT now(),
    reason TEXT NOT NULL,
    changed_by VARCHAR(36) REFERENCES public.users(user_id)
);
CREATE INDEX IF NOT EXISTS ix_child_codes_child_id ON public.child_codes(child_id);

ALTER TABLE public.annual_records ADD CONSTRAINT chk_annual_data_status
    CHECK (data_status IS NULL OR data_status IN ('imported', 'documents_received', 'verified', 'failed'))
    NOT VALID;
"""


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute(SQL)


def downgrade() -> None:
    raise NotImplementedError("Restore from a backup instead (see README).")
