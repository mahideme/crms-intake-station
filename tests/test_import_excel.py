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
    })
    dry = run("children", path, commit=False, year=2026)
    assert dry.counts["children added"] == 2
    assert query("SELECT count(*) FROM children") == [(0,)]

    report = run("children", path, year=2026)
    assert not report.problems
    assert query("SELECT child_id, full_name, woreda, kebele, status FROM children ORDER BY child_id") == [
        ("EMC1", "Abebe Kebede Alemu", "W1", "K1", "Active"), ("KIN7", "Sara Tesfaye Bekele", "W2", "K2", "Active")]
    (rec,) = query("SELECT education_level, father_name, means_of_income, remarks FROM annual_records "
                   "WHERE child_id = 'EMC1' AND reporting_year = 2026")
    assert rec[:3] == ("3", "Kebede Alemu", "Farming")
    assert "father alive/dead: Alive" in rec[3] and "phone: 911000000" in rec[3]

    # Re-running updates the same yearly record instead of adding a second one.
    again = run("children", path, year=2026)
    assert again.counts["children updated"] == 2 and again.counts["2026 records updated"] == 2
    assert query("SELECT count(*) FROM annual_records") == [(2,)]


REPLACE_HEAD = CHILD_HEAD[:8] + ["የልጅ ዕድሜ", "የልጅ ጾታ"] + CHILD_HEAD[8:15] + ["የበፊትና አዲሱ ልጅ ዝምድናቸው ምንድነው"]


def test_replacement_child_gets_a_new_id_and_old_child_keeps_its_own(areas):
    path = workbook(areas / "kids.xlsx", {
        "EMC": [CHILD_HEAD, ["W", "K", "EMC5", "Abebe", "Kebede"], ["W", "K", "EMC9", "Hana", "Girma"]],
        "EMC-old": [["WOREDA ", "KEBELE", "ID CODE", "NAME ", "FATHER NAME", None, "Children code"],
                    ["W", "K", "EMC3", "Old", "Child", None, "EMC1"]],
        "EMC-Replace Here": [["title"], REPLACE_HEAD,
                             ["W", "K", "EMC3", "New", "Child", None, None, "1", 7, "F"] + [None] * 7 + ["Sister"],
                             ["W", "K", "EMC4", "Nobody", "Here"]],
    })
    report = run("children", path, year=2026)
    assert report.counts["replacement children added with new IDs"] == 1
    assert "EMC3 replaced by new ID EMC10" in report.notes
    assert any("EMC4 is not in children" in p for p in report.problems)
    assert query("SELECT child_id, full_name, status FROM children WHERE child_id IN ('EMC3', 'EMC10') "
                 "ORDER BY child_id") == [("EMC10", "New Child", "Active"), ("EMC3", "Old Child", "Replaced")]
    (rec,) = query("SELECT child_age, remarks FROM annual_records WHERE child_id = 'EMC10'")
    assert rec[0] == 7 and rec[1].startswith("replaces EMC3; relationship to replaced child: Sister; sex: F")
    assert query("SELECT count(*) FROM annual_records WHERE child_id = 'EMC3'") == [(1,)]

    # Running the same file again must not hand out another new ID.
    again = run("children", path, year=2026)
    assert again.counts["replacements already imported"] == 1
    assert query("SELECT count(*) FROM children") == [(4,)]
    assert query("SELECT status FROM children WHERE child_id = 'EMC3'") == [("Replaced",)]

    # A later main sheet that lists the new child keeps the link, so the form still gives no second ID.
    run("children", workbook(areas / "next.xlsx", {"EMC": [CHILD_HEAD, ["W", "K", "EMC10", "New", "Child"]]}),
        year=2026)
    (remarks,) = query("SELECT remarks FROM annual_records WHERE child_id = 'EMC10'")[0]
    assert remarks.startswith("replaces EMC3; relationship to replaced child: Sister")
    assert run("children", path, year=2026).counts["replacements already imported"] == 1
    assert query("SELECT count(*) FROM children") == [(4,)]


def test_children_rows_with_bad_ids_or_unknown_areas_are_reported(areas):
    path = workbook(areas / "kids.xlsx", {"EMC": [CHILD_HEAD, ["W", "K", "XYZ1", "A", "B"],
                                                  ["W", "K", "EMC", "A", "B"], ["W", "K", "EMC2", "A", "B"],
                                                  ["W", "K", "EMC2", "C", "D"]]})
    report = run("children", path, year=2026)
    assert report.counts["children added"] == 1
    text = "\n".join(report.problems)
    assert "XYZ is not in region_areas" in text and "not letters followed by digits" in text
    assert "EMC2 already appeared" in text


def test_accounts_restore_awash_zero_flag_odd_numbers_and_ignore_children_code(areas, tmp_path):
    run("children", workbook(areas / "kids.xlsx", {"EMC": [CHILD_HEAD, ["W", "K", "EMC1", "A", "B"]]}), year=2026)
    path = workbook(areas / "acc.xlsx", {
        "Sheet1": [["AREA"] + ACCOUNT_HEAD,
                   ["EMC", 1, "EMC1", "A B", "Guardian G", "01340012345678", "Branch X", None, "KIN9"],
                   ["EMC", 2, "EMC2", "C D", "Guardian G", "01340012345678", "Branch X", None, "EMC1"],
                   ["KIN", 3, "KIN5", "E F", "H", 1000999888777, "Branch Y", None, None],
                   ["KIN", 4, "KIN6", "G H", "I", "12-34", "Branch Y", None, None],
                   ["KIN", 5, "KIN8", "J K", "L", 1320000000001, "Branch Y", None, None]],
        # Same child again on an area sheet: the numeric cell lost its leading 0, still the same account.
        "EMC": [ACCOUNT_HEAD, [1, "EMC1", "A B", "Guardian G", 1340012345678, "Branch X"]],
    })
    check = tmp_path / "check.csv"
    without = run("accounts", path, commit=False)
    assert sum("is not in children" in p for p in without.problems) == 4

    report = run("accounts", path, create_missing_children=True, check_list=str(check))
    assert report.counts["children added from accounts"] == 4
    assert report.counts["account numbers shared by 2+ children (siblings/guardian)"] == 1
    assert report.counts["duplicate rows that agree"] == 1
    assert report.counts["13-digit Awash numbers given back their leading 0"] == 1  # KIN8; EMC1 kept the text
    assert report.counts["accounts stored as needs_check (on check list)"] == 2  # KIN5 (100...) and KIN6
    assert query("SELECT child_id, current_number, status FROM bank_accounts ORDER BY child_id") == [
        ("EMC1", "01340012345678", "imported"), ("EMC2", "01340012345678", "imported"),
        ("KIN5", "1000999888777", "needs_check"), ("KIN6", "12-34", "needs_check"),
        ("KIN8", "01320000000001", "imported")]
    assert query("SELECT full_name FROM children WHERE child_id = 'EMC2'") == [("C D",)]
    rows = check.read_text(encoding="utf-8-sig").splitlines()
    assert rows[0] == "child_id,sheet,row,account_no,reason"
    assert rows[1].startswith("KIN5,Sheet1,4,1000999888777,") and rows[2].startswith("KIN6,Sheet1,5,12-34,")


def test_accounts_that_disagree_across_sheets_go_on_the_check_list(areas, tmp_path):
    path = workbook(areas / "acc.xlsx", {
        "Sheet1": [ACCOUNT_HEAD, [1, "EMC1", "A", "H", "01300000000001", "B"]],
        "EMC": [ACCOUNT_HEAD, [1, "EMC1", "A", "H", "01300000000002", "B"]],
    })
    check = tmp_path / "check.csv"
    report = run("accounts", path, create_missing_children=True, check_list=str(check))
    assert report.counts["children not stored: sheets disagree (on check list)"] == 1
    assert query("SELECT count(*) FROM bank_accounts") == [(0,)]
    assert len(check.read_text(encoding="utf-8-sig").splitlines()) == 3


def test_api_login_cannot_read_bank_accounts(fresh_db):
    from conftest import app_role_url, apply_app_role

    apply_app_role()
    with psycopg.connect(app_role_url("postgresql"), autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT * FROM bank_accounts")
        conn.execute("SELECT count(*) FROM annual_records")


def test_reimport_after_transfer_and_verification_keeps_both(areas):
    """Rows for a transferred child go to its new ID; a checked child-year isn't reset; retired IDs stay unused."""
    path = workbook(areas / "kids.xlsx", {
        "KIN": [CHILD_HEAD, ["W2", "K2", "KIN7", "Sara", "Tesfaye"], ["W2", "K2", "KIN8", "Lily", "Abel"]]})
    run("children", path, year=2026)
    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:  # what POST .../transfer does
        conn.execute("INSERT INTO child_codes (child_id, old_code, old_area_code, reason) "
                     "VALUES ('KIN7', 'KIN7', 'KIN', 'moved')")
        conn.execute("UPDATE children SET child_id = 'EMC1', area_id = (SELECT id FROM region_areas "
                     "WHERE area_code = 'EMC') WHERE child_id = 'KIN7'")
        conn.execute("UPDATE annual_records SET data_status = 'verified' WHERE child_id = 'KIN8'")
    again = run("children", path, year=2026)
    assert "KIN7 was transferred; its row was applied to EMC1" in again.notes
    assert query("SELECT child_id FROM children ORDER BY child_id") == [("EMC1",), ("KIN8",)]
    assert query("SELECT area_code FROM region_areas r JOIN children c ON c.area_id = r.id "
                 "WHERE c.child_id = 'EMC1'") == [("EMC",)]
    assert again.counts["2026 records skipped (already verified)"] == 1
    assert query("SELECT data_status FROM annual_records WHERE child_id = 'KIN8'") == [("verified",)]
    with psycopg.connect(libpq_url(TEST_DB_URL)) as conn:
        assert import_excel.next_child_id(conn, "KIN") == "KIN9"  # KIN7 is retired, KIN8 taken
    assert query("SELECT count(*) FROM audit_logs WHERE action = 'EXCEL_IMPORT'") == [(3,)]  # areas + 2 runs


def test_reimport_leaves_a_year_edited_in_the_app_alone(areas):
    path = workbook(areas / "kids.xlsx", {"KIN": [CHILD_HEAD, ["W2", "K2", "KIN7", "Sara", "Tesfaye"]]})
    run("children", path, year=2026)
    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:  # what PATCH .../years/2026 does
        conn.execute("UPDATE annual_records SET father_name = 'Corrected' WHERE child_id = 'KIN7'")
        conn.execute("INSERT INTO audit_logs (action, entity_type, entity_id) SELECT 'CHILD_YEAR_EDITED', "
                     "'annual_record', annual_id FROM annual_records WHERE child_id = 'KIN7'")
    again = run("children", path, year=2026)
    assert again.counts["2026 records skipped (changed in the app)"] == 1
    assert query("SELECT father_name FROM annual_records WHERE child_id = 'KIN7'") == [("Corrected",)]


def test_reimporting_accounts_leaves_checked_ones_alone(areas, monkeypatch):
    """A verified number or a waiting change is never overwritten by a later import."""
    monkeypatch.setenv("CRMS_BANK_KEY", "")
    path = workbook(areas / "acc.xlsx", {"Sheet1": [ACCOUNT_HEAD, [1, "EMC1", "A", "H", "01300000000001", "B"],
                                                    [2, "EMC2", "C", "H", "01300000000002", "B"]]})
    run("accounts", path, create_missing_children=True)
    with psycopg.connect(libpq_url(TEST_DB_URL), autocommit=True) as conn:
        conn.execute("UPDATE bank_accounts SET status = 'verified', current_number = NULL, current_last4 = '0009' "
                     "WHERE child_id = 'EMC1'")
        conn.execute("UPDATE bank_accounts SET current_last4 = '0002' WHERE child_id = 'EMC2'")
    changed = workbook(areas / "acc2.xlsx", {"Sheet1": [ACCOUNT_HEAD, [1, "EMC1", "A", "H", "01300000000555", "B"],
                                                        [2, "EMC2", "C", "H", "01300000000666", "B"]]})
    report = run("accounts", changed, create_missing_children=True)
    assert report.counts["accounts skipped (checked or changed in the app)"] == 1
    assert query("SELECT child_id, current_number, current_last4, status FROM bank_accounts ORDER BY 1") == [
        ("EMC1", None, "0009", "verified"), ("EMC2", "01300000000666", None, "imported")]
