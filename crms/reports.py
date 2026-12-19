"""Numbers behind the dashboard and the yearly exports (audit T3-5)."""

from collections import defaultdict

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from crms.child_year import STATES
from crms.db import AnnualRecord, BankAccount, Child, RegionArea, User
from crms.security import has_region_access

BANK_STATES = ("verified", "pending_check", "needs_check", "imported", "change_rejected")


def my_area_codes(db: Session, user: User) -> list[str]:
    codes = db.execute(select(RegionArea.area_code).order_by(RegionArea.area_code)).scalars().all()
    return list(codes) if user.role == "admin" else [c for c in codes if has_region_access(db, user, c)]


def dashboard(db: Session, area_codes: list[str], year: int) -> dict:
    """Per area: children, this year's records by state, bank accounts by status; grouped by region."""
    rows = db.execute(
        select(RegionArea.macro_region, RegionArea.area_code, AnnualRecord.data_status, BankAccount.status,
               func.count(Child.child_id))
        .join(Child, Child.area_id == RegionArea.id)
        .outerjoin(AnnualRecord, and_(AnnualRecord.child_id == Child.child_id, AnnualRecord.reporting_year == year))
        .outerjoin(BankAccount, BankAccount.child_id == Child.child_id)
        .where(RegionArea.area_code.in_(area_codes), Child.status.is_distinct_from("Merged"))
        .group_by(RegionArea.macro_region, RegionArea.area_code, AnnualRecord.data_status, BankAccount.status)
    ).all()
    areas: dict[str, dict] = {}
    for region, code, state, bank, n in rows:
        a = areas.setdefault(code, {"area_code": code, "macro_region": region, "children": 0,
                                    "years": defaultdict(int), "bank": defaultdict(int)})
        a["children"] += n
        a["years"]["no record" if state is None else (state if state in STATES else "other")] += n
        a["bank"]["no account" if bank is None else (bank if bank in BANK_STATES else "other")] += n
    regions: dict[str, dict] = {}
    totals = {"children": 0, "years": defaultdict(int), "bank": defaultdict(int)}
    for a in sorted(areas.values(), key=lambda x: (x["macro_region"], x["area_code"])):
        r = regions.setdefault(a["macro_region"], {"macro_region": a["macro_region"], "areas": [],
                                                   "children": 0, "years": defaultdict(int)})
        r["areas"].append(a)
        r["children"] += a["children"]
        for k, v in a["years"].items():
            r["years"][k] += v
            totals["years"][k] += v
        for k, v in a["bank"].items():
            totals["bank"][k] += v
        totals["children"] += a["children"]
    return {"year": year, "regions": list(regions.values()), "totals": totals}


def yearly_rows(db: Session, area_codes: list[str], year: int) -> list[tuple]:
    """One row per child of the areas: the year's state and the bank status, number masked."""
    return db.execute(
        select(RegionArea.macro_region, RegionArea.area_code, Child.child_id, Child.full_name, Child.sex,
               Child.birth_date, Child.status, AnnualRecord.data_status, AnnualRecord.child_age,
               AnnualRecord.guardian_name, AnnualRecord.school_name, AnnualRecord.education_level,
               BankAccount.current_holder, BankAccount.current_last4, BankAccount.status)
        .join(Child, Child.area_id == RegionArea.id)
        .outerjoin(AnnualRecord, and_(AnnualRecord.child_id == Child.child_id, AnnualRecord.reporting_year == year))
        .outerjoin(BankAccount, BankAccount.child_id == Child.child_id)
        .where(RegionArea.area_code.in_(area_codes), Child.status.is_distinct_from("Merged"))
        .order_by(RegionArea.macro_region, RegionArea.area_code, Child.child_id)
    ).all()
