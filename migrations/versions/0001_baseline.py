"""Baseline: the schema in migrate_crms.sql (live crms_db reconciled with the repo).

Revision ID: 0001
Revises:
"""

from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

BASELINE_SQL = Path(__file__).resolve().parents[2] / "migrate_crms.sql"


def upgrade() -> None:
    # Straight to psycopg, inside Alembic's transaction: the file has '::' casts, '%' and $$ bodies
    # that SQLAlchemy's parameter handling would misread. With no parameters psycopg sends it as is.
    op.get_bind().connection.driver_connection.execute(BASELINE_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("Restore from a backup instead (see README).")
