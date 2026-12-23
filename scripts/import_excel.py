"""Import the 2025/2026 Excel workbooks into the CRMS database.

Three kinds of workbook, imported in this order:

  areas     the area reference list (REGION, ZONE, WOREDA, AREA CODE)
  accounts  bank accounts (ID Code, Beneficiary Name, Account Holder Name, Account No, Branch)
  children  child profiles, one sheet per area code, Amharic or English headings

Admins can do the same with the desktop app's Import Excel screen, which needs no
commands. Nothing is written unless you pass --commit. Without it the script reads the
workbook, checks every row against the database and prints what it would do.
With --commit everything is written in one transaction: any database error
rolls the whole file back.

  set CRMS_IMPORT_DATABASE_URL=postgresql://postgres:PASSWORD@127.0.0.1:5432/crms_db
  python scripts\\import_excel.py areas    "4 MAHI (2).xlsx"
  python scripts\\import_excel.py accounts G4.xlsx --create-missing-children
  python scripts\\import_excel.py children "Seb. 2026 EMC-KIN-MOK to Update.xlsx" --year 2026
  ... then the same again with --commit

Columns are found by their heading, never by position.

Children: sheets named "...-old" hold children who were replaced; they are
imported with status Replaced. Sheets named "...Replace..." or "...here" hold
the new children: each gets a NEW ID (next free number for its area) and its
yearly record notes "replaces <old ID>", so histories and payments stay apart.
Run the accounts import before the children import, so new IDs are above every
ID in the accounts workbook. In account workbooks those sheets are skipped.

Accounts: a 13-digit number starting with 13 is an Awash number that lost its
leading 0 in Excel and gets it back. A number in no known format, or a child
whose sheets disagree, goes on the check list CSV (it holds account numbers:
keep it on the host PC). Bank data is readable only by the database owner, not
by the API's crms_app login (see create_app_role.sql). With CRMS_BANK_KEY set the
numbers are encrypted in the same transaction; otherwise run
scripts/encrypt_bank_numbers.py afterwards.
In account sheets the "Children code" column is ignored: it does not line up
with its row in the samples. "ID Code" is used instead.
"""

import argparse
import os
import sys
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from crms.excel_import import next_child_id, run  # noqa: E402, F401  (tests use next_child_id)


def main(argv: Optional[list[str]] = None) -> int:
    load_dotenv()  # CRMS_BANK_KEY and the database URL from .env, like the API
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("kind", choices=("areas", "children", "accounts"))
    p.add_argument("workbook")
    p.add_argument("--year", type=int, help="reporting year (Gregorian) for a children workbook")
    p.add_argument("--create-missing-children", action="store_true",
                   help="accounts only: add a child (name = beneficiary) when the ID is not in children yet")
    p.add_argument("--check-list", help="accounts only: CSV of rows someone must check "
                   "(default: <workbook>-to-check.csv next to the workbook)")
    p.add_argument("--commit", action="store_true", help="write to the database (default: dry run)")
    p.add_argument("--database-url", default=os.environ.get("CRMS_IMPORT_DATABASE_URL"))
    args = p.parse_args(argv)
    if not args.database_url:
        p.error("set CRMS_IMPORT_DATABASE_URL or pass --database-url")
    if args.kind == "children" and not (args.year and 2000 <= args.year <= 2100):
        p.error("children needs --year, the Gregorian reporting year, e.g. --year 2026")
    check_list = args.check_list or os.path.splitext(args.workbook)[0] + "-to-check.csv"
    report = run(args.kind, args.workbook, args.database_url, args.commit, args.year,
                 args.create_missing_children, check_list)
    report.print(committed=args.commit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
