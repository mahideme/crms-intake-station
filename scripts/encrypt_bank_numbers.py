"""Encrypt the plain-text bank account numbers in the database (audit T3-4).

Run as the database owner after `alembic upgrade head` and after every accounts import
(the import also does it itself when CRMS_BANK_KEY is set). Safe to run again.

  python scripts/encrypt_bank_numbers.py --new-key        print a new key (do this once)
  set CRMS_BANK_KEY=<key>   and   CRMS_MIGRATE_DATABASE_URL=postgresql://postgres@.../crms_db
  python scripts/encrypt_bank_numbers.py

Keep a copy of the key apart from the database backups: without it the numbers are lost.
"""

import argparse
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from crms.bank_crypto import encrypt_plaintext, load_key, new_key  # noqa: E402


def main(argv=None) -> int:
    load_dotenv()  # CRMS_BANK_KEY and CRMS_MIGRATE_DATABASE_URL from .env, like the API
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--new-key", action="store_true", help="print a new random key and stop")
    p.add_argument("--database-url", default=os.environ.get("CRMS_MIGRATE_DATABASE_URL", ""))
    args = p.parse_args(argv)
    if args.new_key:
        print(new_key())
        return 0
    key = load_key()
    url = args.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    if not url:
        p.error("set CRMS_MIGRATE_DATABASE_URL or pass --database-url (database owner)")
    with psycopg.connect(url) as conn:
        n = encrypt_plaintext(conn, key)
        conn.commit()
    print(f"{n} accounts encrypted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
