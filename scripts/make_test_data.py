"""Fill a THROWAWAY test database with made-up data, to try the desktop app by hand.

Never run it on the real database. It refuses unless the database the app would really use
(CRMS_DATABASE_URL, else DATABASE_URL) is named crms_test or ends in _test, the database holds no
children or users yet, and CRMS_STORAGE_ROOT is set in this window to a folder with "test" in its name.
Everything here is invented (no real children, names or account numbers).

  set CRMS_DATABASE_URL=postgresql+psycopg://postgres:PASSWORD@127.0.0.1:5432/crms_test
  set CRMS_STORAGE_ROOT=C:\\CRMS_test_data
  set CRMS_BANK_KEY=<from python scripts\\encrypt_bank_numbers.py --new-key>   (optional, for Bank Check)
  alembic upgrade head            (with CRMS_MIGRATE_DATABASE_URL set to the same URL)
  python scripts\\make_test_data.py

Users (password for all: Test-Pass-2026): admin, org1, org2 (organizers of TSA), emp1 (employee of TSA).
"""

import os
import sys
import uuid
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
SHELL_STORAGE_ROOT = os.environ.get("CRMS_STORAGE_ROOT", "")  # read before .env, so .env can't supply it
load_dotenv()

PASSWORD = "Test-Pass-2026"
YEAR = date.today().year
NAMES = ["Abebe Kebede", "Sara Tesfaye", "Lily Abel", "Dawit Haile", "Hana Girma", "Yonas Bekele",
         "Meron Alemu", "Kidus Tadesse", "Ruth Mulugeta", "Samuel Desta"]


def target_problem(db_name: str | None, storage_root: str) -> str | None:
    """Why this run must stop, or None. Checked before anything touches the database or disk."""
    name = (db_name or "").lower()
    if not (name == "crms_test" or name.endswith("_test")):
        return f"the app would use database '{db_name}'; only crms_test or a name ending in _test is allowed."
    if not storage_root:
        return "set CRMS_STORAGE_ROOT in this window (e.g. C:\\CRMS_test_data) to keep photos out of the real folder."
    if "test" not in Path(storage_root).name.lower():
        return f"CRMS_STORAGE_ROOT '{storage_root}' must be a folder with 'test' in its name."
    return None


def database_name() -> str | None:
    from crms.db import engine  # the same address the API uses (CRMS_DATABASE_URL first)

    return engine.url.database


def main() -> int:
    problem = target_problem(database_name(), SHELL_STORAGE_ROOT)
    if problem:
        print(f"Refusing: {problem}")
        return 1
    from PIL import Image, ImageDraw, ImageFilter

    from crms import bank_crypto
    from crms.config import ORIGINALS_DIR
    from crms.db import AnnualRecord, BankAccount, Child, DocumentPhoto, RegionArea, SessionLocal, User
    from crms.security import hash_password

    try:
        key = bank_crypto.load_key()
    except bank_crypto.BankKeyMissing:
        key = None

    def photo(db, child_id, year, colour, blurred=False):
        im = Image.new("RGB", (480, 600), colour)
        d = ImageDraw.Draw(im)
        d.ellipse((140, 120, 340, 360), outline="black", width=6)
        d.text((150, 420), f"{child_id} {year}", fill="black")
        for i in range(0, 480, 24):
            d.line((i, 500, i + 12, 600), fill="white", width=3)
        if blurred:
            im = im.filter(ImageFilter.GaussianBlur(8))
        path = ORIGINALS_DIR / f"{uuid.uuid4()}.jpg"
        im.save(path, "JPEG")
        db.add(DocumentPhoto(doc_id=str(uuid.uuid4()), child_id=child_id, reporting_year=year,
                             doc_type="child_photo", original_filename=path.name, standardized_filename=path.name,
                             storage_path=str(path), match_status="confirmed"))

    with SessionLocal() as db:
        if db.query(User).first() or db.query(Child).first():
            print("Refusing: this database already has users or children. Drop and recreate the test database.")
            return 1
        areas = {}
        for code, region in (("TSA", "Test Region 1"), ("TSB", "Test Region 2")):
            areas[code] = RegionArea(macro_region=region, area_code=code, is_active=True)
            db.add(areas[code])
        db.flush()
        for name, role, area in (("admin", "admin", "TSA"), ("org1", "organizer", "TSA"),
                                 ("org2", "organizer", "TSA"), ("emp1", "employee", "TSA")):
            db.add(User(user_id=name, username=name, full_name=f"Test {name}", role=role, assigned_cluster=area,
                        is_active=True, password_hash=hash_password(PASSWORD)))
        colours = ["#f4c7a1", "#c9a27e", "#e0b089", "#a87b5a", "#f1d3b3"]
        for code, area in areas.items():
            for i, name in enumerate(NAMES, start=1):
                cid = f"{code}{i}"
                db.add(Child(child_id=cid, area_id=area.id, full_name=name, status="Active",
                             sex="F" if i % 2 else "M", birth_date=date(2014 + i % 5, 1 + i % 12, 1 + i)))
                db.flush()
                db.add(AnnualRecord(annual_id=str(uuid.uuid4()), child_id=cid, reporting_year=YEAR - 1,
                                    data_status="verified", child_age=8 + i % 5, guardian_name=f"Guardian of {name}"))
                state = ["documents_received"] * 5 + ["imported"] * 3 + ["failed"] * 2
                db.add(AnnualRecord(annual_id=str(uuid.uuid4()), child_id=cid, reporting_year=YEAR,
                                    data_status=state[i - 1], child_age=9 + i % 5,
                                    guardian_name=f"Guardian of {name}"))
                c = colours[i % len(colours)]
                if i <= 3:
                    photo(db, cid, YEAR - 2, c)  # first photo -> 3-way comparison
                if i <= 7:
                    photo(db, cid, YEAR - 1, c)
                if i <= 5 or i >= 9:
                    photo(db, cid, YEAR, c if i != 4 else "#7fa7d9", blurred=(i == 2))  # TSA4: different photo
                if key:
                    number = f"0130000{code == 'TSB':d}{i:06d}" if i != 6 else "01300000000005"  # TSA5/TSA6 share
                    enc, last4, digest = bank_crypto.sealed(key, number)
                    db.add(BankAccount(account_id=str(uuid.uuid4()), child_id=cid, beneficiary_name=name,
                                       current_holder=f"Guardian of {name}", current_branch="Test branch",
                                       current_number_enc=enc, current_last4=last4, current_number_hash=digest,
                                       status="imported" if i % 3 else "needs_check"))
            # a likely duplicate of child 1 (same name and birth date, different ID)
            db.add(Child(child_id=f"{code}11", area_id=area.id, full_name=NAMES[0].upper() + ".", status="Active",
                         sex="F", birth_date=date(2015, 2, 2)))
        db.commit()
    print(f"Done. Areas TSA and TSB, 22 children, photos for {YEAR - 2}-{YEAR}, users admin/org1/org2/emp1 "
          f"(password {PASSWORD}). Bank accounts: {'yes' if key else 'no (CRMS_BANK_KEY not set)'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
