"""Dashboard screen: counters for the current batch, and per-area progress with exports (audit T3-5)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from crms_desktop.scan import CATEGORIES

STATE_LABELS = {
    "imported": "Not started",
    "documents_received": "Photos received",
    "verified": "Verified",
    "failed": "Needs new photo",
    "no record": "No record this year",
}


def backup_text(info: dict | None, now: datetime | None = None) -> tuple[str, bool]:
    """(line for the Dashboard, True when it needs attention)."""
    if not info or not info.get("set_up"):
        return "Backups are not set up yet. Ask your admin to run Install CRMS on the main computer.", True
    if not info.get("last_ok"):
        return f"No backup has worked yet. {info.get('message', '')}".strip(), True
    last = datetime.fromisoformat(info["last_ok"])
    days = ((now or datetime.now(timezone.utc)) - last).days
    when = "today" if days == 0 else "yesterday" if days == 1 else f"{days} days ago"
    if days >= 2 or not info.get("ok"):
        return f"Last good backup: {when}. {info.get('message', '')} Tell your admin.".strip(), True
    return f"Last good backup: {when}.", False


class DashboardView:
    """Mixed into CRMSIntakeStationWindow; uses its widgets and client."""

    def _build_dashboard_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        kpi_group = QGroupBox("Today's work && server")
        grid = QGridLayout(kpi_group)

        self.kpi_batch_label = QLabel("Active Batch: None")
        self.kpi_backend_label = QLabel("Server: not checked yet")
        self.kpi_imported_label = QLabel("Imported / Classified: 0 / 0")
        self.kpi_failed_label = QLabel("Failed Intake Items: 0")
        self.kpi_backup_label = QLabel("Last backup: not checked yet")

        self.refresh_health_btn = QPushButton("Check server")
        self.refresh_health_btn.clicked.connect(self.on_check_health)

        grid.addWidget(self.kpi_batch_label, 0, 0)
        grid.addWidget(self.kpi_backend_label, 0, 1)
        grid.addWidget(self.refresh_health_btn, 0, 2)
        grid.addWidget(self.kpi_imported_label, 1, 0)
        grid.addWidget(self.kpi_failed_label, 1, 1)
        grid.addWidget(self.kpi_backup_label, 2, 0, 1, 3)

        excel_group = QGroupBox("Historical Excel (Up to 2026) && Annual Excel Reports (2027+)")
        ex_layout = QVBoxLayout(excel_group)

        row1 = QHBoxLayout()
        self.legacy_excel_edit = QLineEdit()
        self.legacy_excel_edit.setPlaceholderText("Select pre-2027 Excel workbook (.xlsx)...")
        self.browse_legacy_btn = QPushButton("Browse ≤2026 Excel")
        self.import_legacy_btn = QPushButton("Stage Legacy Import")
        row1.addWidget(self.legacy_excel_edit, 1)
        row1.addWidget(self.browse_legacy_btn)
        row1.addWidget(self.import_legacy_btn)

        row2 = QHBoxLayout()
        self.report_year_spin = QSpinBox()
        self.report_year_spin.setRange(2000, 2100)
        self.report_year_spin.setValue(date.today().year)
        self.report_area_edit = QLineEdit()
        self.report_area_edit.setPlaceholderText("Area (empty = all mine)")
        self.refresh_dashboard_btn = QPushButton("Show progress")
        self.refresh_dashboard_btn.clicked.connect(self.on_refresh_dashboard)
        self.export_report_btn = QPushButton("Export Excel (per child)")
        self.export_report_btn.clicked.connect(lambda: self.on_export_report("xlsx"))
        self.export_pdf_btn = QPushButton("Export PDF (summary)")
        self.export_pdf_btn.clicked.connect(lambda: self.on_export_report("pdf"))
        for w in (QLabel("Year:"), self.report_year_spin, self.report_area_edit, self.refresh_dashboard_btn,
                  self.export_report_btn, self.export_pdf_btn):
            row2.addWidget(w)
        row2.addStretch(1)
        self.dashboard_table = QTableWidget(0, 0)
        self.dashboard_table.setEditTriggers(QTableWidget.NoEditTriggers)

        ex_layout.addLayout(row1)
        ex_layout.addLayout(row2)
        ex_layout.addWidget(self.dashboard_table)

        self.activity_log = QTextEdit()
        self.activity_log.setReadOnly(True)
        self.activity_log.setPlaceholderText("Recent batch, migration, and report activity...")

        layout.addWidget(kpi_group)
        layout.addWidget(excel_group, 2)
        layout.addWidget(self.activity_log, 1)

        # Not built yet; these used to log fake "queued" messages (audit T2-7).
        for btn in (self.browse_legacy_btn, self.import_legacy_btn):
            btn.setEnabled(False)
            btn.setToolTip("Not available yet")
        return page

    def on_refresh_dashboard(self) -> None:
        year, area = self.report_year_spin.value(), self.report_area_edit.text().strip().upper()
        self.runner.run(fn=lambda: self.client.get_dashboard(year, area),
                        on_success=self._on_dashboard, on_error=self._on_error)

    def _on_dashboard(self, data: dict) -> None:
        states = sorted(data["totals"]["years"])
        head = ["Region", "Area", "Children", *[STATE_LABELS.get(s, s) for s in states]]
        rows = [[r["macro_region"], a["area_code"], a["children"], *[a["years"].get(s, 0) for s in states]]
                for r in data["regions"] for a in r["areas"]]
        rows.append(["All", "", data["totals"]["children"], *[data["totals"]["years"].get(s, 0) for s in states]])
        t = self.dashboard_table
        t.setColumnCount(len(head))
        t.setHorizontalHeaderLabels(head)
        t.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, value in enumerate(row):
                t.setItem(i, j, QTableWidgetItem(str(value)))
        t.resizeColumnsToContents()

    def on_export_report(self, fmt: str) -> None:
        year, area = self.report_year_spin.value(), self.report_area_edit.text().strip().upper()
        default = f"crms_{year}_{area or 'all'}.{fmt}"
        path, _ = QFileDialog.getSaveFileName(self, "Save export", default, f"*.{fmt}")
        if not path:
            return

        def save():
            Path(path).write_bytes(self.client.export_yearly(year, fmt, area))
            return path

        self.runner.run(fn=save, on_success=lambda p: self.statusBar().showMessage(f"Saved {p} (confidential)"),
                        on_error=self._on_error)

    def _refresh_counters(self) -> None:
        self._save_draft()  # every change to the intake ends here, so this is the autosave point
        total = len(self.intake_items)
        counts = {c: 0 for c in CATEGORIES}
        classified = 0
        for it in self.intake_items:
            counts[it.category] = counts.get(it.category, 0) + 1
            if it.category != "Unclassified":
                classified += 1

        confirmed_pairs = sum(1 for r in self.paired_records if r.confirmed)
        self.counters_label.setText(
            f"Total: {total} | Unclassified: {counts['Unclassified']} | "
            f"Child Photos: {counts['Child Photos']} | Application Forms: {counts['Application Forms']} | "
            f"Account Books: {counts['Account Books']} | Education Information: {counts['Education Information']} | "
            f"Confirmed Pairs: {confirmed_pairs}/{len(self.paired_records)} | Failed: {len(self.failed_items)}"
        )
        self.kpi_imported_label.setText(
            f"Imported / Classified: {total} / {classified} | Pairs: {confirmed_pairs}"
        )
        self.kpi_failed_label.setText(f"Failed Intake Items: {len(self.failed_items)}")

