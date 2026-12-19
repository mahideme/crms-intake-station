"""Import the 2025/2026 Excel workbooks into the CRMS database.

Three kinds of workbook, imported in this order:

  areas     the area reference list (REGION, ZONE, WOREDA, AREA CODE)
  children  child profiles, one sheet per area code, Amharic or English headings
  accounts  bank accounts (ID Code, Beneficiary Name, Account Holder Name, Account No, Branch)

Nothing is written unless you pass --commit. Without it the script reads the
workbook, checks every row against the database and prints what it would do.
With --commit everything is written in one transaction: any database error
rolls the whole file back.

  set CRMS_IMPORT_DATABASE_URL=postgresql://postgres:PASSWORD@127.0.0.1:5432/crms_db
  python scripts\\import_excel.py areas    "4 MAHI (2).xlsx"
  python scripts\\import_excel.py children "Seb. 2026 EMC-KIN-MOK to Update.xlsx" --year 2026
  python scripts\\import_excel.py accounts G4.xlsx --create-missing-children
  ... then the same again with --commit

Columns are found by their heading, never by position. Sheets whose name
contains "old", "replace" or "here" are listed in the report but not imported.
In account sheets the "Children code" column is ignored: it does not line up
with its row in the samples. "ID Code" is used instead.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable, Optional

import openpyxl
import psycopg

CHILD_ID_RE = re.compile(r"^([A-Z]{2,4})(\d+)$")
SKIP_SHEET_WORDS = ("OLD", "REPLACE", "HERE")
HEADER_SCAN_ROWS = 10

CHILD_FIELDS = {
    "woreda": ("ወረዳ", "WOREDA"),
    "kebele": ("ቀበሌ", "KEBELE"),
    "child_id": ("መለያ ቁጥር", "ID CODE"),
    "name": ("የልጅ ስም", "NAME"),
    "father": ("የአባት ስም", "FATHER NAME"),
    "mother": ("የእናት ስም", "MOTHER NAME"),
    "health": ("የልጅ ጤንነት", "HEALTY STATUS", "HEALTH STATUS"),
    "grade": ("ክፍል", "GRADE"),
    "father_alive": ("አባት አለ", "FATHER A"),
    "mother_alive": ("እናት አለች", "MOTHER A"),
    "brothers": ("የወንድም ብዛት", "NO. OF BRO"),
    "sisters": ("የእህት ብዛት", "NO. OF SIS"),
    "guardian": ("አሳዳጊ ከወላጅ", "PROXY NAME"),
    "relationship": ("አሳዳጊና የልጅ ዝምድና", "PROXY & CHILD"),
    "phone": ("ስልክ ቁጥር", "PHONE"),
    "income": ("የመተዳደሪያ", "MEANS OF INCOME", "INCOME"),
}
ACCOUNT_FIELDS = {
    "child_id": ("ID CODE",),
    "beneficiary": ("BENEFICIARY NAME",),
    "holder": ("ACCOUNT HOLDER NAME",),
    "number": ("ACCOUNT NO",),
    "branch": ("BRANCH",),
}
AREA_FIELDS = {
    "region": ("REGION",),
    "zone": ("ZONE",),
    "woreda": ("WOREDA",),
    "area_code": ("AREA CODE",),
}


def norm_heading(value) -> str:
    """Upper-case, single-spaced, without a leading year such as '2018 '."""
    text = " ".join(str(value or "").split()).upper()
    return re.sub(r"^\d{4}\s+", "", text)


def find_header(rows: list[tuple], fields: dict[str, tuple[str, ...]]) -> Optional[tuple[int, dict[str, int]]]:
    """Return (header row index, {field: column}) for the first row holding the ID heading."""
    key_field = "area_code" if "area_code" in fields else "child_id"
    for r, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        headings = [norm_heading(c) for c in row]
        columns: dict[str, int] = {}
        for name, aliases in fields.items():
            for c, heading in enumerate(headings):
                if heading and any(heading.startswith(norm_heading(a)) for a in aliases):
                    columns.setdefault(name, c)
                    break
        if key_field in columns:
            return r, columns
    return None


def cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(str(value).split())


def normalize_child_id(value) -> str:
    return cell_text(value).replace(" ", "").replace("-", "").upper()


def normalize_account_number(value) -> tuple[str, bool]:
    """Return (digits as text, True if the cell was a number and may have lost leading zeros)."""
    was_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return cell_text(value).replace(" ", ""), was_number


@dataclass
class Report:
    counts: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def problem(self, sheet: str, row: int, text: str) -> None:
        self.counts["rows with problems"] += 1
        self.problems.append(f"{sheet} row {row}: {text}")

    def print(self, committed: bool, limit: int = 200) -> None:
        print("COMMITTED" if committed else "DRY RUN: nothing written (add --commit to write)")
        for note in self.notes:
            print(f"  note: {note}")
        for key in sorted(self.counts):
            print(f"  {key}: {self.counts[key]}")
        for line in self.problems[:limit]:
            print(f"  problem: {line}")
        if len(self.problems) > limit:
            print(f"  ... and {len(self.problems) - limit} more problems")


def iter_sheets(path: str, fields: dict, report: Report, skip_named: bool = True):
    """Yield (sheet name, excel row number, {field: value}) for every data row."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            title = ws.title.strip()
            if skip_named and any(w in title.upper() for w in SKIP_SHEET_WORDS):
                report.notes.append(f"sheet '{title}' skipped by name ({max(len(rows) - 1, 0)} rows)")
                continue
            found = find_header(rows, fields)
            if not found:
                if any(any(c is not None for c in row) for row in rows):
                    report.notes.append(f"sheet '{title}' skipped: no ID heading found")
                continue
            header_row, columns = found
            report.counts["sheets read"] += 1
            for offset, row in enumerate(rows[header_row + 1:], start=header_row + 2):
                values = {name: (row[c] if c < len(row) else None) for name, c in columns.items()}
                if not any(cell_text(v) for v in values.values()):
                    continue
                yield title, offset, values
    finally:
        wb.close()


def area_ids(conn) -> dict[str, int]:
    return {code: id_ for id_, code in conn.execute("SELECT id, area_code FROM region_areas")}


def area_for(child_id: str, areas: dict[str, int]) -> tuple[Optional[str], Optional[int]]:
    m = CHILD_ID_RE.match(child_id)
    if not m:
        return None, None
    return m.group(1), areas.get(m.group(1))


# ---------------------------------------------------------------- areas


def import_areas(conn, path: str, report: Report) -> None:
    by_code: dict[str, dict] = {}
    region = zone = ""  # merged cells: REGION and ZONE are only filled on the first row of their block
    for sheet, row, v in iter_sheets(path, AREA_FIELDS, report, skip_named=False):
        if cell_text(v.get("region")):
            region, zone = cell_text(v.get("region")), cell_text(v.get("zone"))
        else:
            zone = cell_text(v.get("zone")) or zone
        v = {**v, "region": region, "zone": zone}
        code = cell_text(v.get("area_code")).upper()
        if not code:
            report.counts["area rows without a code (skipped)"] += 1
            continue
        if not re.fullmatch(r"[A-Z]{2,4}", code):
            report.problem(sheet, row, "area code missing or not 2-4 letters")
            continue
        entry = by_code.setdefault(code, {"region": "", "zone": "", "woredas": []})
        entry["region"] = entry["region"] or cell_text(v.get("region"))
        entry["zone"] = entry["zone"] or cell_text(v.get("zone"))
        woreda = cell_text(v.get("woreda"))
        if woreda and woreda not in entry["woredas"]:
            entry["woredas"].append(woreda)
    existing = area_ids(conn)
    for code, e in sorted(by_code.items()):
        if code in existing:
            report.counts["areas already present"] += 1
            continue
        if not e["region"]:
            report.problem("areas", 0, f"{code} has no REGION")
            continue
        conn.execute(
            "INSERT INTO region_areas (macro_region, zone, woreda, area_code, is_active) "
            "VALUES (%s, %s, %s, %s, TRUE)",
            (e["region"][:50], e["zone"][:100] or None, ", ".join(e["woredas"])[:100] or None, code),
        )
        report.counts["areas added"] += 1


# ---------------------------------------------------------------- children


def build_remarks(v: dict) -> Optional[str]:
    parts = []
    for label, key in (
        ("father alive/dead", "father_alive"),
        ("mother alive/dead", "mother_alive"),
        ("brothers", "brothers"),
        ("sisters", "sisters"),
        ("guardian relationship", "relationship"),
        ("phone", "phone"),
    ):
        text = cell_text(v.get(key))
        if text:
            parts.append(f"{label}: {text}")
    return "; ".join(parts) or None


def import_children(conn, path: str, year: int, report: Report) -> None:
    areas = area_ids(conn)
    seen: dict[str, str] = {}
    for sheet, row, v in iter_sheets(path, CHILD_FIELDS, report):
        child_id = normalize_child_id(v.get("child_id"))
        prefix, area_id = area_for(child_id, areas)
        if not prefix:
            report.problem(sheet, row, f"ID '{child_id}' is not letters followed by digits")
            continue
        if area_id is None:
            report.problem(sheet, row, f"area code {prefix} is not in region_areas (import the areas first)")
            continue
        if child_id in seen:
            report.problem(sheet, row, f"{child_id} already appeared on sheet '{seen[child_id]}'; second row skipped")
            continue
        seen[child_id] = sheet
        name, father = cell_text(v.get("name")), cell_text(v.get("father"))
        if not name:
            report.problem(sheet, row, f"{child_id} has no child name")
            continue
        full_name = f"{name} {father}".strip()[:150]
        result = conn.execute(
            "INSERT INTO children (child_id, area_id, woreda, kebele, full_name, status) "
            "VALUES (%s, %s, %s, %s, %s, 'Active') "
            "ON CONFLICT (child_id) DO UPDATE SET area_id = EXCLUDED.area_id, woreda = EXCLUDED.woreda, "
            "kebele = EXCLUDED.kebele, full_name = EXCLUDED.full_name "
            "RETURNING (xmax = 0)",
            (child_id, area_id, cell_text(v.get("woreda"))[:100] or None,
             cell_text(v.get("kebele"))[:100] or None, full_name),
        ).fetchone()
        report.counts["children added" if result[0] else "children updated"] += 1
        # Update in place (photo_verifications rows may point at the record), insert if there is none yet.
        record = (
            cell_text(v.get("health"))[:100] or None, cell_text(v.get("grade"))[:100] or None,
            father[:150] or None, cell_text(v.get("mother"))[:150] or None,
            cell_text(v.get("guardian"))[:150] or None, cell_text(v.get("income"))[:150] or None,
            build_remarks(v),
        )
        replaced = conn.execute(
            "UPDATE annual_records SET health_status = %s, education_level = %s, father_name = %s, "
            "mother_name = %s, guardian_name = %s, means_of_income = %s, remarks = %s, "
            "data_status = 'imported', updated_at = now() WHERE child_id = %s AND reporting_year = %s",
            (*record, child_id, year),
        ).rowcount
        if not replaced:
            conn.execute(
                "INSERT INTO annual_records (annual_id, child_id, reporting_year, health_status, education_level, "
                "father_name, mother_name, guardian_name, means_of_income, remarks, data_status, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'imported', now())",
                (str(uuid.uuid4()), child_id, year, *record),
            )
        report.counts[f"{year} records updated" if replaced else f"{year} records added"] += 1


# ---------------------------------------------------------------- accounts


def import_accounts(conn, path: str, report: Report, create_missing_children: bool) -> None:
    areas = area_ids(conn)
    rows: dict[str, tuple[str, int, dict]] = {}
    conflicts: set[str] = set()
    for sheet, row, v in iter_sheets(path, ACCOUNT_FIELDS, report):
        child_id = normalize_child_id(v.get("child_id"))
        if not CHILD_ID_RE.match(child_id):
            report.problem(sheet, row, f"ID '{child_id}' is not letters followed by digits")
            continue
        number, was_number = normalize_account_number(v.get("number"))
        entry = {
            "beneficiary": cell_text(v.get("beneficiary")),
            "holder": cell_text(v.get("holder")),
            "number": number,
            "branch": cell_text(v.get("branch")),
            "was_number": was_number,
        }
        if child_id in rows:
            first_sheet, _, first = rows[child_id]
            same = all(first[k].upper() == entry[k].upper() for k in ("holder", "branch")) and (
                first["number"].lstrip("0") == entry["number"].lstrip("0")
            )
            if same and first["was_number"] and not entry["was_number"]:
                rows[child_id] = (sheet, row, entry)  # keep the text cell: it still has its leading zeros
            if not same:
                conflicts.add(child_id)
                report.problem(sheet, row, f"{child_id} differs from its row on sheet '{first_sheet}'")
            else:
                report.counts["duplicate rows that agree"] += 1
            continue
        rows[child_id] = (sheet, row, entry)

    holders_by_number: dict[str, set[str]] = defaultdict(set)
    existing = {cid for (cid,) in conn.execute("SELECT child_id FROM children")}
    for child_id, (sheet, row, e) in sorted(rows.items()):
        if child_id in conflicts:
            report.counts["children skipped: rows disagree"] += 1
            continue
        if not e["number"]:
            report.problem(sheet, row, f"{child_id} has no account number")
            continue
        if not re.fullmatch(r"\d{6,20}", e["number"]):
            report.problem(sheet, row, f"{child_id} account number is not 6-20 digits")
            continue
        if e["was_number"]:
            report.counts["account numbers stored as Excel numbers (check leading zeros)"] += 1
        if child_id not in existing:
            prefix, area_id = area_for(child_id, areas)
            if not create_missing_children:
                report.problem(sheet, row, f"{child_id} is not in children (use --create-missing-children)")
                continue
            if area_id is None:
                report.problem(sheet, row, f"area code {prefix} is not in region_areas (import the areas first)")
                continue
            if not e["beneficiary"]:
                report.problem(sheet, row, f"{child_id} is new and has no beneficiary name")
                continue
            conn.execute(
                "INSERT INTO children (child_id, area_id, full_name, status) VALUES (%s, %s, %s, 'Active')",
                (child_id, area_id, e["beneficiary"][:150]),
            )
            existing.add(child_id)
            report.counts["children added from accounts"] += 1
        holders_by_number[e["number"]].add(child_id)
        result = conn.execute(
            "INSERT INTO bank_accounts (account_id, child_id, beneficiary_name, current_holder, current_number, "
            "current_branch, status, updated_at) VALUES (%s, %s, %s, %s, %s, %s, 'imported', now()) "
            "ON CONFLICT (child_id) DO UPDATE SET beneficiary_name = EXCLUDED.beneficiary_name, "
            "current_holder = EXCLUDED.current_holder, current_number = EXCLUDED.current_number, "
            "current_branch = EXCLUDED.current_branch, status = 'imported', updated_at = now() "
            "RETURNING (xmax = 0)",
            (str(uuid.uuid4()), child_id, (e["beneficiary"] or e["holder"])[:150], e["holder"][:150] or None,
             e["number"][:50], e["branch"][:100] or None),
        ).fetchone()
        report.counts["accounts added" if result[0] else "accounts updated"] += 1
    shared = [n for n, ids in holders_by_number.items() if len(ids) > 1]
    if shared:
        report.counts["account numbers shared by 2+ children (siblings/guardian)"] = len(shared)


# ---------------------------------------------------------------- main


def run(kind: str, path: str, database_url: str, commit: bool, year: Optional[int] = None,
        create_missing_children: bool = False) -> Report:
    report = Report()
    steps: dict[str, Callable] = {
        "areas": lambda c: import_areas(c, path, report),
        "children": lambda c: import_children(c, path, year, report),
        "accounts": lambda c: import_accounts(c, path, report, create_missing_children),
    }
    url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(url) as conn:
        steps[kind](conn)
        if commit:
            conn.commit()
        else:
            conn.rollback()
    return report


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("kind", choices=("areas", "children", "accounts"))
    p.add_argument("workbook")
    p.add_argument("--year", type=int, help="reporting year (Gregorian) for a children workbook")
    p.add_argument("--create-missing-children", action="store_true",
                   help="accounts only: add a child (name = beneficiary) when the ID is not in children yet")
    p.add_argument("--commit", action="store_true", help="write to the database (default: dry run)")
    p.add_argument("--database-url", default=os.environ.get("CRMS_IMPORT_DATABASE_URL"))
    args = p.parse_args(argv)
    if not args.database_url:
        p.error("set CRMS_IMPORT_DATABASE_URL or pass --database-url")
    if args.kind == "children" and not (args.year and 2000 <= args.year <= 2100):
        p.error("children needs --year, the Gregorian reporting year, e.g. --year 2026")
    report = run(args.kind, args.workbook, args.database_url, args.commit, args.year, args.create_missing_children)
    report.print(committed=args.commit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
