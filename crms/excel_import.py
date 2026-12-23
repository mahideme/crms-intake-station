"""Read the office's Excel workbooks (areas, bank accounts, children) into CRMS.

Used by the Import Excel screen (crms/routes/imports.py) and by scripts/import_excel.py, whose
docstring says how each kind of workbook is read.
"""

from __future__ import annotations

import csv
import json
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Callable, Optional, Union

import openpyxl
import psycopg

from crms.bank_crypto import BankKeyMissing, encrypt_plaintext, load_key, sealed

Workbook = Union[str, BinaryIO]  # a path, or an open file (an upload)
CHILD_ID_RE = re.compile(r"^([A-Z]{2,4})(\d+)$")
SKIP_SHEET_WORDS = ("OLD", "REPLACE", "HERE")
HEADER_SCAN_ROWS = 10
# Account number formats taken as correct; anything else is stored as needs_check and put on the check list.
# Only 14 digits from 013 (Awash) is certain. 13 digits from 100 (maybe another bank) and 15 digits from 013
# are kept exactly as typed but checked by a person first (makk, 2026-12-19: "use safest option").
VALID_ACCOUNT_RE = re.compile(r"013\d{11}")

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
    "age": ("የልጅ ዕድሜ", "AGE"),
    "sex": ("የልጅ ጾታ", "SEX"),
    "replaced_relationship": ("የበፊትና አዲሱ",),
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
    """Return (account number as text, True if a leading 0 was put back).

    Excel drops the leading 0 of an Awash number typed as a number: 13 digits
    starting with 13 are given it back. 13-digit numbers starting with 100
    (another bank's format) are left as they are.
    """
    text = cell_text(value).replace(" ", "")
    if re.fullmatch(r"13\d{11}", text):
        return "0" + text, True
    return text, False


@dataclass
class Report:
    counts: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    to_check: list[tuple] = field(default_factory=list)  # accounts: child, sheet, row, number, reason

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


def iter_sheets(path: Workbook, fields: dict, report: Report, skip_named: bool = True, needs: str = ""):
    """Yield (sheet name, excel row number, {field: value}) for every data row.

    needs: a column that must be there too, so a file of another kind isn't read as this one."""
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
            if needs and needs not in columns:
                report.notes.append(f"sheet '{title}' skipped: no {fields[needs][-1]} heading found")
                continue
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


def import_areas(conn, path: Workbook, report: Report) -> None:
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


def sheet_kind(title: str) -> str:
    """'old' = data of a child who was replaced, 'replace' = the new child, 'main' = everything else."""
    upper = title.upper()
    if "OLD" in upper:
        return "old"
    if "REPLACE" in upper or "HERE" in upper:
        return "replace"
    return "main"


def build_remarks(v: dict, first: tuple[str, ...] = ()) -> Optional[str]:
    parts = list(first)
    for label, key in (
        ("sex", "sex"),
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


def to_int(value) -> Optional[int]:
    try:
        return int(float(cell_text(value)))
    except (ValueError, OverflowError):
        return None


def write_annual_record(conn, child_id: str, year: int, v: dict, report: Report, remarks: Optional[str]) -> None:
    """Update this child's record for the year in place (photo_verifications may point at it), else add one.

    A record already past 'imported' (documents received, verified, failed), or started or edited in the
    app, is left alone and reported, so a workbook never overwrites newer work."""
    state = conn.execute(
        "SELECT data_status, annual_id FROM annual_records WHERE child_id = %s AND reporting_year = %s",
        (child_id, year),
    ).fetchone()
    if state and state[0] not in (None, "imported"):
        report.counts[f"{year} records skipped (already {state[0]})"] += 1
        return
    if state and conn.execute(
        "SELECT 1 FROM audit_logs WHERE entity_type = 'annual_record' AND entity_id = %s "
        "AND action IN ('CHILD_YEAR_STARTED', 'CHILD_YEAR_EDITED') LIMIT 1", (state[1],)
    ).fetchone():
        report.counts[f"{year} records skipped (changed in the app)"] += 1
        return
    # Keep the "replaces <old ID>" link when a main sheet later re-imports the new child for the same year:
    # the replacement step relies on it to avoid handing out a second ID.
    (old,) = conn.execute(
        "SELECT remarks FROM annual_records WHERE child_id = %s AND reporting_year = %s LIMIT 1", (child_id, year)
    ).fetchone() or (None,)
    if old and old.startswith("replaces ") and not (remarks or "").startswith("replaces "):
        link = [p for p in old.split("; ") if p.startswith(("replaces ", "relationship to replaced child: "))]
        remarks = "; ".join(link + ([remarks] if remarks else []))
    record = (
        to_int(v.get("age")),
        cell_text(v.get("health"))[:100] or None, cell_text(v.get("grade"))[:100] or None,
        cell_text(v.get("father"))[:150] or None, cell_text(v.get("mother"))[:150] or None,
        cell_text(v.get("guardian"))[:150] or None, cell_text(v.get("income"))[:150] or None,
        remarks,
    )
    updated = conn.execute(
        "UPDATE annual_records SET child_age = COALESCE(%s, child_age), health_status = %s, education_level = %s, "
        "father_name = %s, mother_name = %s, guardian_name = %s, means_of_income = %s, remarks = %s, "
        "data_status = 'imported', updated_at = now() WHERE child_id = %s AND reporting_year = %s "
        "AND (data_status IS NULL OR data_status = 'imported')",
        (*record, child_id, year),
    ).rowcount
    if not updated:
        conn.execute(
            "INSERT INTO annual_records (annual_id, child_id, reporting_year, child_age, health_status, "
            "education_level, father_name, mother_name, guardian_name, means_of_income, remarks, data_status, "
            "updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'imported', now())",
            (str(uuid.uuid4()), child_id, year, *record),
        )
    report.counts[f"{year} records updated" if updated else f"{year} records added"] += 1


def full_name_of(v: dict) -> str:
    return f"{cell_text(v.get('name'))} {cell_text(v.get('father'))}".strip()[:150]


def import_child_row(conn, sheet, row, v, year, areas, seen, report, replaced: bool) -> None:
    child_id = normalize_child_id(v.get("child_id"))
    prefix, area_id = area_for(child_id, areas)
    if not prefix:
        report.problem(sheet, row, f"ID '{child_id}' is not letters followed by digits")
        return
    if area_id is None:
        report.problem(sheet, row, f"area code {prefix} is not in region_areas (import the areas first)")
        return
    if child_id in seen:
        report.problem(sheet, row, f"{child_id} already appeared on sheet '{seen[child_id]}'; second row skipped")
        return
    seen[child_id] = sheet
    if not cell_text(v.get("name")):
        report.problem(sheet, row, f"{child_id} has no child name")
        return
    moved_to = current_id(conn, child_id)
    if moved_to:  # transferred since this workbook was made: update the child where it is now
        report.notes.append(f"{child_id} was transferred; its row was applied to {moved_to}")
        child_id = moved_to
        area_id = conn.execute("SELECT area_id FROM children WHERE child_id = %s", (child_id,)).fetchone()[0]
    # A child on an "-old" sheet has been replaced; once Replaced, a child stays Replaced.
    added = conn.execute(
        "INSERT INTO children (child_id, area_id, woreda, kebele, full_name, status) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (child_id) DO UPDATE SET area_id = EXCLUDED.area_id, woreda = EXCLUDED.woreda, "
        "kebele = EXCLUDED.kebele, full_name = EXCLUDED.full_name, "
        "status = CASE WHEN EXCLUDED.status = 'Replaced' THEN 'Replaced' ELSE children.status END "
        "RETURNING (xmax = 0)",
        (child_id, area_id, cell_text(v.get("woreda"))[:100] or None, cell_text(v.get("kebele"))[:100] or None,
         full_name_of(v), "Replaced" if replaced else "Active"),
    ).fetchone()[0]
    what = "replaced children" if replaced else "children"
    report.counts[f"{what} added" if added else f"{what} updated"] += 1
    write_annual_record(conn, child_id, year, v, report, build_remarks(v))


def next_child_id(conn, prefix: str) -> str:
    """Next free number, never an ID a transferred child once had (child_codes)."""
    (highest,) = conn.execute(
        "SELECT max(substring(c from %s)::int) FROM (SELECT child_id AS c FROM children WHERE child_id ~ %s "
        "UNION ALL SELECT old_code FROM child_codes WHERE old_code ~ %s) x",
        (f"^{prefix}([0-9]+)$", f"^{prefix}[0-9]+$", f"^{prefix}[0-9]+$"),
    ).fetchone()
    return f"{prefix}{(highest or 0) + 1}"


def current_id(conn, child_id: str) -> Optional[str]:
    """The child's ID today if child_id is one it had before a transfer, else None."""
    row = conn.execute("SELECT child_id FROM child_codes WHERE old_code = %s", (child_id,)).fetchone()
    return row[0] if row else None


def import_replacement_row(conn, sheet, row, v, year, areas, report) -> None:
    """The new child gets a new ID; the old child keeps its ID, history and payments, marked Replaced."""
    old_id = normalize_child_id(v.get("child_id"))
    prefix, area_id = area_for(old_id, areas)
    if not prefix or area_id is None:
        report.problem(sheet, row, f"replaced child ID '{old_id}' is not valid or its area is not in region_areas")
        return
    if not cell_text(v.get("name")):
        report.problem(sheet, row, f"replacement form for {old_id} is not filled in yet (no child name)")
        return
    moved_to = current_id(conn, old_id)
    if moved_to:
        report.notes.append(f"replaced child {old_id} was transferred; using {moved_to}")
        old_id = moved_to
        prefix, area_id = area_for(old_id, areas)
    if not conn.execute("SELECT 1 FROM children WHERE child_id = %s", (old_id,)).fetchone():
        report.problem(sheet, row, f"replaced child {old_id} is not in children (its '-old' row is missing)")
        return
    marker = f"replaces {old_id}"
    done = conn.execute(
        "SELECT child_id FROM annual_records WHERE remarks = %s OR remarks LIKE %s LIMIT 1",
        (marker, f"{marker};%"),
    ).fetchone()
    if done:
        report.counts["replacements already imported"] += 1
        return
    new_id = next_child_id(conn, prefix)
    conn.execute(
        "INSERT INTO children (child_id, area_id, woreda, kebele, full_name, status) "
        "VALUES (%s, %s, %s, %s, %s, 'Active')",
        (new_id, area_id, cell_text(v.get("woreda"))[:100] or None, cell_text(v.get("kebele"))[:100] or None,
         full_name_of(v)),
    )
    conn.execute("UPDATE children SET status = 'Replaced' WHERE child_id = %s", (old_id,))
    first = [marker]
    relation = cell_text(v.get("replaced_relationship"))
    if relation:
        first.append(f"relationship to replaced child: {relation}")
    write_annual_record(conn, new_id, year, v, report, build_remarks(v, tuple(first)))
    report.counts["replacement children added with new IDs"] += 1
    report.notes.append(f"{old_id} replaced by new ID {new_id}")


def import_children(conn, path: Workbook, year: int, report: Report) -> None:
    areas = area_ids(conn)
    by_kind: dict[str, list] = {"main": [], "old": [], "replace": []}
    for sheet, row, v in iter_sheets(path, CHILD_FIELDS, report, skip_named=False, needs="name"):
        by_kind[sheet_kind(sheet)].append((sheet, row, v))
    seen: dict[str, str] = {}
    for kind in ("main", "old"):
        for sheet, row, v in by_kind[kind]:
            import_child_row(conn, sheet, row, v, year, areas, seen, report, replaced=(kind == "old"))
    for sheet, row, v in by_kind["replace"]:
        import_replacement_row(conn, sheet, row, v, year, areas, report)


# ---------------------------------------------------------------- accounts


def write_check_list(path: str, items: list[tuple]) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["child_id", "sheet", "row", "account_no", "reason"])
        w.writerows(sorted(items))


def import_accounts(conn, path: Workbook, report: Report, create_missing_children: bool,
                    check_list: Optional[str] = None, key: Optional[bytes] = None) -> None:
    """With key, numbers are encrypted before they reach the database, and the plain-text columns are never
    named: the API's crms_app login may not touch those. Without it they go in plain for encrypt_accounts."""
    areas = area_ids(conn)
    rows: dict[str, tuple[str, int, dict]] = {}
    conflicts: set[str] = set()
    to_check = report.to_check
    for sheet, row, v in iter_sheets(path, ACCOUNT_FIELDS, report, needs="number"):
        child_id = normalize_child_id(v.get("child_id"))
        if not CHILD_ID_RE.match(child_id):
            report.problem(sheet, row, f"ID '{child_id}' is not letters followed by digits")
            continue
        child_id = current_id(conn, child_id) or child_id  # transferred since the workbook was made
        number, padded = normalize_account_number(v.get("number"))
        entry = {
            "beneficiary": cell_text(v.get("beneficiary")),
            "holder": cell_text(v.get("holder")),
            "number": number,
            "branch": cell_text(v.get("branch")),
            "padded": padded,
        }
        if child_id in rows:
            first_sheet, first_row, first = rows[child_id]
            if all(first[k].upper() == entry[k].upper() for k in ("holder", "number", "branch")):
                report.counts["duplicate rows that agree"] += 1
                continue
            if child_id not in conflicts:
                conflicts.add(child_id)
                to_check.append((child_id, first_sheet, first_row, first["number"], "differs from another sheet"))
            to_check.append((child_id, sheet, row, number, "differs from another sheet"))
            continue
        rows[child_id] = (sheet, row, entry)

    holders_by_number: dict[str, set[str]] = defaultdict(set)
    existing = {cid for (cid,) in conn.execute("SELECT child_id FROM children")}
    had_account = {cid for (cid,) in conn.execute("SELECT child_id FROM bank_accounts")}
    secret = ("current_number_enc", "current_last4", "current_number_hash")
    # an empty number leaves none on file; the encrypt step fills the encrypted columns from a plain number
    columns = secret if key else ("current_number", *secret)
    sql = (
        f"INSERT INTO bank_accounts (account_id, child_id, beneficiary_name, current_holder, current_branch, status, "
        f"updated_at, {', '.join(columns)}) VALUES (%s, %s, %s, %s, %s, %s, now(), "
        f"{', '.join(['%s'] * len(columns))}) "
        "ON CONFLICT (child_id) DO UPDATE SET beneficiary_name = EXCLUDED.beneficiary_name, "
        "current_holder = EXCLUDED.current_holder, current_branch = EXCLUDED.current_branch, "
        "status = EXCLUDED.status, updated_at = now(), "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in columns) +
        # An account someone checked, approved, rejected or proposed a change for in the app is left alone.
        " WHERE coalesce(bank_accounts.status, 'imported') IN ('imported', 'needs_check') "
        "AND bank_accounts.proposed_by IS NULL AND bank_accounts.checked_by IS NULL RETURNING child_id")
    for child_id, (sheet, row, e) in sorted(rows.items()):
        if child_id in conflicts:
            report.counts["children not stored: sheets disagree (on check list)"] += 1
            continue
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
        status = "imported"
        if e["padded"]:
            report.counts["13-digit Awash numbers given back their leading 0"] += 1
        if not VALID_ACCOUNT_RE.fullmatch(e["number"]):
            status = "needs_check"
            to_check.append((child_id, sheet, row, e["number"], "account number format not recognised"))
            report.counts["accounts stored as needs_check (on check list)"] += 1
        if e["number"]:
            holders_by_number[e["number"]].add(child_id)
        number = e["number"][:50] or None
        if key:
            values = sealed(key, number) if number else (None, None, None)
        else:
            values = (number, None, None, None)
        written = conn.execute(sql, (
            str(uuid.uuid4()), child_id, (e["beneficiary"] or e["holder"] or child_id)[:150],
            e["holder"][:150] or None, e["branch"][:100] or None, status, *values)).fetchone()
        if written is None:
            report.counts["accounts skipped (checked or changed in the app)"] += 1
            report.notes.append(f"{child_id}: account not updated, it was checked or changed in the app")
            continue
        report.counts["accounts updated" if child_id in had_account else "accounts added"] += 1
    shared = [n for n, ids in holders_by_number.items() if len(ids) > 1]
    if shared:
        report.counts["account numbers shared by 2+ children (siblings/guardian)"] = len(shared)
    if to_check and check_list:
        write_check_list(check_list, to_check)
        report.notes.append(f"{len(to_check)} rows to check written to {check_list} (holds account numbers)")


# ---------------------------------------------------------------- run


def encrypt_accounts(conn, report: Report) -> None:
    try:
        key = load_key()
    except BankKeyMissing:
        report.notes.append("CRMS_BANK_KEY not set: numbers stay plain text until "
                            "scripts/encrypt_bank_numbers.py is run")
        return
    report.counts["accounts encrypted"] = encrypt_plaintext(conn, key)


def run(kind: str, path: str, database_url: str, commit: bool, year: Optional[int] = None,
        create_missing_children: bool = False, check_list: Optional[str] = None) -> Report:
    report = Report()
    steps: dict[str, Callable] = {
        "areas": lambda c: import_areas(c, path, report),
        "children": lambda c: import_children(c, path, year, report),
        "accounts": lambda c: import_accounts(c, path, report, create_missing_children, check_list),
    }
    url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(url) as conn:
        steps[kind](conn)
        if kind == "accounts":
            encrypt_accounts(conn, report)
        if commit:
            conn.execute(
                "INSERT INTO audit_logs (action, entity_type, entity_id, details_json) VALUES (%s, %s, %s, %s)",
                ("EXCEL_IMPORT", "import", kind,
                 json.dumps({"note": Path(path).name, "after": dict(report.counts), "problems": len(report.problems)})),
            )
            conn.commit()
        else:
            conn.rollback()
    return report
