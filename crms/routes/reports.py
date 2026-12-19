"""Dashboard and yearly exports (audit T3-5).

Everything is limited to the areas the user may see. Exports carry who made them and when on every
page/sheet, show bank numbers masked, and each one is written to the audit log.
"""

import io
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy.orm import Session

from crms import reports
from crms.bank_crypto import masked
from crms.db import User
from crms.security import audit, get_current_user, get_db, require_role

router = APIRouter()
EXPORTERS = {"organizer", "admin"}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ROW_HEAD = ["Region", "Area", "Child ID", "Name", "Sex", "Birth date", "Child status", "Year status", "Age",
            "Guardian", "School", "Education", "Account holder", "Account no.", "Bank status"]


def _areas(db: Session, user: User, area_code: Optional[str]) -> list[str]:
    mine = reports.my_area_codes(db, user)
    if area_code:
        if area_code not in mine:
            raise HTTPException(status_code=404, detail="Area not found in your regions")
        return [area_code]
    return mine


def _stamp(user: User) -> str:
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"CONFIDENTIAL - CRMS export by {user.username} on {when} - do not share outside the programme"


@router.get("/dashboard")
def get_dashboard(year: int, area_code: Optional[str] = None, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    require_role(user, EXPORTERS)
    return reports.dashboard(db, _areas(db, user, area_code), year)


@router.get("/exports/yearly.xlsx")
def export_xlsx(year: int, area_code: Optional[str] = None, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    require_role(user, EXPORTERS)
    areas = _areas(db, user, area_code)
    stamp = _stamp(user)
    wb = Workbook()
    ws = wb.active
    ws.title = "Children"
    ws.append([stamp])
    ws["A1"].font = Font(bold=True, color="C00000")
    ws.append(ROW_HEAD)
    rows = reports.yearly_rows(db, areas, year)
    for r in rows:
        ws.append([*r[:13], masked(r[13]), r[14]])
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str) and cell.value.startswith("="):
                cell.data_type = "s"  # a name typed as "=..." stays text, never a formula
    summary = wb.create_sheet("Summary")
    summary.append([stamp])
    summary["A1"].font = Font(bold=True, color="C00000")
    data = reports.dashboard(db, areas, year)
    states = sorted(data["totals"]["years"])
    summary.append(["Region", "Area", "Children", *states])
    for region in data["regions"]:
        for a in region["areas"]:
            summary.append([region["macro_region"], a["area_code"], a["children"],
                            *[a["years"].get(s, 0) for s in states]])
    summary.append(["All", "", data["totals"]["children"], *[data["totals"]["years"].get(s, 0) for s in states]])
    for sheet in (ws, summary):
        sheet.oddHeader.center.text = stamp.replace("&", "&&")  # & starts a format code in Excel headers
        sheet.oddFooter.center.text = "Page &P of &N"
        sheet.freeze_panes = "A3"
    buf = io.BytesIO()
    wb.save(buf)
    audit(db, user.user_id, "EXPORT_CREATED", "export", f"yearly.xlsx {year}",
          after={"format": "xlsx", "year": year, "areas": areas, "rows": len(rows)})
    db.commit()
    return Response(buf.getvalue(), media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="crms_{year}_{area_code or "all"}.xlsx"'})


@router.get("/exports/yearly.pdf")
def export_pdf(year: int, area_code: Optional[str] = None, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """Summary by area (counts only, no names), for printing or sending to the office."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    require_role(user, EXPORTERS)
    areas = _areas(db, user, area_code)
    data = reports.dashboard(db, areas, year)
    stamp = _stamp(user)
    states = sorted(data["totals"]["years"])
    table = [["Region", "Area", "Children", *states]]
    for region in data["regions"]:
        for a in region["areas"]:
            table.append([region["macro_region"], a["area_code"], a["children"],
                          *[a["years"].get(s, 0) for s in states]])
    table.append(["All", "", data["totals"]["children"], *[data["totals"]["years"].get(s, 0) for s in states]])

    def page(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.red)
        canvas.drawString(30, doc.pagesize[1] - 20, stamp)
        canvas.drawRightString(doc.pagesize[0] - 30, 15, f"Page {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), title=f"CRMS {year}")
    t = Table(table, repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                           ("FONTSIZE", (0, 0), (-1, -1), 8)]))
    doc.build([Paragraph(f"CRMS yearly summary {year}", getSampleStyleSheet()["Title"]), t],
              onFirstPage=page, onLaterPages=page)
    audit(db, user.user_id, "EXPORT_CREATED", "export", f"yearly.pdf {year}",
          after={"format": "pdf", "year": year, "areas": areas, "rows": len(table) - 2})
    db.commit()
    return Response(buf.getvalue(), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="crms_{year}_{area_code or "all"}.pdf"'})
