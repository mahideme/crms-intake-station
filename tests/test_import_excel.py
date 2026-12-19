"""Excel import of areas, children and bank accounts (audit T3-6). Workbooks here are synthetic."""

import openpyxl
import psycopg
import pytest

import import_excel
from conftest import TEST_DB_URL, libpq_url

CHILD_HEAD = ["ወረዳ", "ቀበሌ", "መለያ ቁጥር", "የልጅ ስም", "የአባት ስም", "የእናት ስም", "የልጅ ጤንነት", "2018 ክፍል",
              "አባት አለ\\ሞቷል", "እናት አለች\\ሞታለች", "የወንድም ብዛት", "የእህት ብዛት",
              "አሳዳጊ ከወላጅ ውጪ ከሆነ ስም", "አሳዳጊና የልጅ ዝምድና", "ስልክ ቁጥር", "የመተዳደሪያ የገቢ ምንጭ"]
ACCOUNT_HEAD = ["S/N", "ID Code", "Beneficiary Name", "Account Holder Name", "Account No", "Branch", None,
                "Children code"]


def workbook(path, sheets):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for row in rows:
            ws.append(row)
    wb.save(path)
    return str(path)


def query(sql, *params):
    with psycopg.connect(libpq_url(TEST_DB_URL)) as conn:
        return conn.execute(sql, params).fetchall()


def run(kind, path, commit=True, **kw):
    return import_excel.run(kind, path, TEST_DB_URL, commit, **kw)


@pytest.fixture
def areas(fresh_db, tmp_path):
    path = workbook(tmp_path / "areas.xlsx", {"Sheet2": [
        ["REGION", "ZONE", "WOREDA ", "AREA CODE"],
        ["OROMIA", "Zone A", "W1", "EMC"],
        ["OROMIA", None, "W2", "EMC"],
        ["AMHARA", None, None, "KIN"],
        [None, None, None, "DES"],  # merged REGION cell: belongs to AMHARA
        [None, None, "W3", None],
        ["AMHARA", None, None, "bad1"],
    ]})
    report = run("areas", path)
    assert report.counts["areas added"] == 3
    assert len(report.problems) == 1
    return tmp_path


def test_areas_are_added_once_per_code(areas):
    assert query("SELECT area_code, macro_region, woreda FROM region_areas ORDER BY area_code") == [
        ("DES", "AMHARA", None), ("EMC", "OROMIA", "W1, W2"), ("KIN", "AMHARA", None)]
    report = run("areas", str(areas / "areas.xlsx"))
    assert report.counts["areas already present"] == 3 and "areas added" not in report.counts


def test_children_dry_run_writes_nothing_and_commit_writes_by_heading(areas):
    # EMC has an extra leading column, KIN does not: columns must be found by heading.
    path = workbook(areas / "kids.xlsx", {
        "EMC": [[None] + CHILD_HEAD, [1, "W1", "K1", "emc1", "Abebe", "Kebede Alemu", "Mother A", "Good", "3",
                                      "Alive", "Dead", 2, 1, None, None, 911000000, "Farming"]],
        "KIN": [CHILD_HEAD, ["W2", "K2", "KIN7", "Sara", "Tesfaye Bekele", "Mother B", None, None]],
        "EMC-old": [["WOREDA", "ID CODE", "NAME"], ["W1", "EMC1", "Somebody Else"]],
        "KIN here": [["note"], CHILD_HEAD, ["W2", "K2", "KIN7", "Other"]],
    })
    dry = run("children", path, commit=False, year=2026)
    assert dry.counts["children added"] == 2
    assert query("SELECT count(*) FROM children") == [(0,)]

    report = run("children", path, year=2026)
    assert not report.problems
    assert sum("skipped by name" in n for n in report.notes) == 2
    assert query("SELECT child_id, full_name, woreda, kebele FROM children ORDER BY child_id") == [
        ("EMC1", "Abebe Kebede Alemu", "W1", "K1"), ("KIN7", "Sara Tesfaye Bekele", "W2", "K2")]
    (rec,) = query("SELECT education_level, father_name, means_of_income, remarks FROM annual_records "
                   "WHERE child_id = 'EMC1' AND reporting_year = 2026")
    assert rec[:3] == ("3", "Kebede Alemu", "Farming")
    assert "father alive/dead: Alive" in rec[3] and "phone: 911000000" in rec[3]

    # Re-running updates the same yearly record instead of adding a second one.
    again = run("children", path, year=2026)
    assert again.counts["children updated"] == 2 and again.counts["2026 records updated"] == 2
    assert query("SELECT count(*) FROM annual_records") == [(2,)]


def test_children_rows_with_bad_ids_or_unknown_areas_are_reported(areas):
    path = workbook(areas / "kids.xlsx", {"EMC": [CHILD_HEAD, ["W", "K", "XYZ1", "A", "B"],
                                                  ["W", "K", "EMC", "A", "B"], ["W", "K", "EMC2", "A", "B"],
                                                  ["W", "K", "EMC2", "C", "D"]]})
    report = run("children", path, year=2026)
    assert report.counts["children added"] == 1
    text = "\n".join(report.problems)
    assert "XYZ is not in region_areas" in text and "not letters followed by digits" in text
    assert "EMC2 already appeared" in text


def test_accounts_use_id_code_not_children_code_and_keep_numbers_as_text(areas):
    run("children", workbook(areas / "kids.xlsx", {"EMC": [CHILD_HEAD, ["W", "K", "EMC1", "A", "B"]]}), year=2026)
    path = workbook(areas / "acc.xlsx", {
        "Sheet1": [["AREA"] + ACCOUNT_HEAD,
                   ["EMC", 1, "EMC1", "A B", "Guardian G", "0100012345678", "Branch X", None, "KIN9"],
                   ["EMC", 2, "EMC2", "C D", "Guardian G", "0100012345678", "Branch X", None, "EMC1"],
                   ["KIN", 3, "KIN5", "E F", "H", 1000999888777, "Branch Y", None, None],
                   ["KIN", 4, "KIN6", "G H", "I", "12-34", "Branch Y", None, None]],
        # Same child again on an area sheet: the numeric cell lost its leading zero, still the same account.
        "EMC": [ACCOUNT_HEAD, [1, "EMC1", "A B", "Guardian G", 100012345678, "Branch X"]],
    })
    without = run("accounts", path, commit=False)
    assert "accounts added" in without.counts
    assert sum("is not in children" in p for p in without.problems) == 2

    report = run("accounts", path, create_missing_children=True)
    assert report.counts["children added from accounts"] == 2
    assert report.counts["account numbers shared by 2+ children (siblings/guardian)"] == 1
    assert report.counts["duplicate rows that agree"] == 1
    assert any("KIN6 account number is not 6-20 digits" in p for p in report.problems)
    assert query("SELECT child_id, current_number, current_holder FROM bank_accounts ORDER BY child_id") == [
        ("EMC1", "0100012345678", "Guardian G"), ("EMC2", "0100012345678", "Guardian G"),
        ("KIN5", "1000999888777", "H")]
    assert query("SELECT full_name FROM children WHERE child_id = 'EMC2'") == [("C D",)]


def test_accounts_that_disagree_across_sheets_are_skipped(areas):
    path = workbook(areas / "acc.xlsx", {
        "Sheet1": [ACCOUNT_HEAD, [1, "EMC1", "A", "H", "1111111111", "B"]],
        "EMC": [ACCOUNT_HEAD, [1, "EMC1", "A", "H", "2222222222", "B"]],
    })
    report = run("accounts", path, create_missing_children=True)
    assert report.counts["children skipped: rows disagree"] == 1
    assert query("SELECT count(*) FROM bank_accounts") == [(0,)]
