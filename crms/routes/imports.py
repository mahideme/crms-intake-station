"""Import Excel (admins): check a workbook and say what it would change, then save it.

The same request does both; without save nothing is written. The reading is done by crms/excel_import.py.
"""

import re
from typing import Literal, Optional
from zipfile import BadZipFile

import psycopg
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy.orm import Session

from crms import bank_crypto, excel_import
from crms.config import MAX_UPLOAD_BYTES
from crms.db import User
from crms.logs import log
from crms.security import audit, get_current_user, get_db, require_role

router = APIRouter()

KIND_NAMES = {"areas": "an area list", "accounts": "a bank account list", "children": "a child information file"}
# The importer's own words (scripts/import_excel.py prints them) in the words staff use.
PLAIN = {
    "accounts stored as needs_check (on check list)": "bank numbers that look wrong (check them in Bank Check)",
    "children not stored: sheets disagree (on check list)": "accounts not saved: the sheets disagree",
    "13-digit Awash numbers given back their leading 0": "Awash numbers that got their lost first 0 back",
    "account numbers shared by 2+ children (siblings/guardian)": "bank numbers used by more than one child",
}


def _plain(text: str) -> str:
    text = PLAIN.get(text, text).replace("is not in region_areas", "is not in CRMS")
    text = re.sub(r"^(\d{4}) records", r"yearly details for \1", text)
    return text.replace("is not in children", "is not in CRMS").replace("documents_received", "photos received")


def _problems(report: excel_import.Report) -> list[str]:
    """Rows that aren't saved. Numbers that only look wrong are saved, and wait in Bank Check."""
    disagree: dict[str, list[str]] = {}
    for child_id, sheet, row, _number, reason in report.to_check:
        if reason == "differs from another sheet":
            disagree.setdefault(child_id, []).append(f"{sheet} row {row}")
    return [_plain(p) for p in report.problems] + [
        f"{child_id}: the account is not the same in {' and '.join(places)}" for child_id, places in disagree.items()]


@router.post("/admin/import/{kind}")
def import_workbook(kind: Literal["areas", "accounts", "children"], file: UploadFile = File(...),
                    year: Optional[int] = Form(default=None), save: bool = Form(default=False),
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_role(user, {"admin"})
    if kind == "children" and not (year and 2000 <= year <= 2100):
        raise HTTPException(status_code=422, detail="Choose the year these children's details are for")
    if (file.size or 0) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=422, detail="File exceeds size limit")
    key = None
    if kind == "accounts":
        try:
            key = bank_crypto.load_key()
        except bank_crypto.BankKeyMissing as exc:
            raise HTTPException(status_code=503, detail=f"Bank accounts can't be imported: {exc}") from exc

    actor, report = user.user_id, excel_import.Report()
    conn = db.connection().connection.driver_connection  # same transaction as db: all of the file or nothing
    try:
        if kind == "areas":
            excel_import.import_areas(conn, file.file, report)
        elif kind == "children":
            excel_import.import_children(conn, file.file, year, report)
        else:
            excel_import.import_accounts(conn, file.file, report, create_missing_children=True, key=key)
        if not report.counts["sheets read"]:
            raise HTTPException(status_code=422, detail=f"This doesn't look like {KIND_NAMES[kind]}: "
                                                        "its column headings were not found")
        if save:
            audit(db, actor, "EXCEL_IMPORT", "import", kind, details=file.filename or "",
                  after={**report.counts, "problems": len(report.problems)})
            db.commit()
    except (BadZipFile, InvalidFileException, KeyError, ValueError) as exc:
        log.warning("Import Excel: unreadable workbook: %r", exc)
        raise HTTPException(status_code=422, detail="This file can't be read. Open it in Excel, save it as "
                                                    "an Excel Workbook (.xlsx) and try again") from exc
    except psycopg.Error as exc:
        log.warning("Import Excel: database refused the file: %r", exc)
        raise HTTPException(status_code=409, detail="CRMS couldn't save this file, so nothing from it was saved. "
                                                    "Someone may be changing the same records. Try again") from exc
    finally:
        db.rollback()  # a check, or a failed import, leaves nothing behind
    counts = [{"what": _plain(k), "count": n} for k, n in report.counts.items()
              if n and k != "rows with problems"]
    return {"saved": save, "counts": counts, "problems": _problems(report), "notes": [_plain(n) for n in report.notes]}
