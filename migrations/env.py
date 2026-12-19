"""Run migrations as the database owner. The API's crms_app login can't change the schema."""

import os

from alembic import context
from sqlalchemy import create_engine

url = context.get_x_argument(as_dictionary=True).get("url") or os.environ.get("CRMS_MIGRATE_DATABASE_URL")
if not url:
    raise SystemExit("Set CRMS_MIGRATE_DATABASE_URL to the database owner's URL (or pass -x url=...).")

engine = create_engine(url, future=True)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=None, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
