"""Bank numbers encrypted in the database, with a maker-checker step (audit T3-4).

Adds encrypted copies of the account numbers, the last 4 digits for display, a keyed hash to find
accounts shared by several children, and who proposed / checked a change. The plain-text columns
stay until scripts/encrypt_bank_numbers.py has encrypted them (it needs CRMS_BANK_KEY, which a
migration does not have); that script then empties them. The API login never reads them
(column grants in create_app_role.sql).

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

SQL = """
ALTER TABLE public.bank_accounts
    ADD COLUMN IF NOT EXISTS current_number_enc BYTEA,
    ADD COLUMN IF NOT EXISTS current_last4 VARCHAR(4),
    ADD COLUMN IF NOT EXISTS current_number_hash VARCHAR(64),
    ADD COLUMN IF NOT EXISTS proposed_number_enc BYTEA,
    ADD COLUMN IF NOT EXISTS proposed_last4 VARCHAR(4),
    ADD COLUMN IF NOT EXISTS proposed_by VARCHAR(36) REFERENCES public.users(user_id),
    ADD COLUMN IF NOT EXISTS proposed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS checked_by VARCHAR(36) REFERENCES public.users(user_id),
    ADD COLUMN IF NOT EXISTS checked_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS check_note TEXT;
CREATE INDEX IF NOT EXISTS ix_bank_number_hash ON public.bank_accounts(current_number_hash);
"""


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute(SQL)


def downgrade() -> None:
    raise NotImplementedError("Restore from a backup instead (see README).")
