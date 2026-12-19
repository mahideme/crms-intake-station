"""Dashboard screen: counters for the current batch."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from crms_desktop.scan import CATEGORIES


class DashboardView:
    """Mixed into CRMSIntakeStationWindow; uses its widgets and client."""

    def _build_dashboard_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        kpi_group = QGroupBox("Current Batch & Database Status")
        grid = QGridLayout(kpi_group)

        self.kpi_batch_label = QLabel("Active Batch: None")
        self.kpi_backend_label = QLabel("Backend: Unknown")
        self.kpi_imported_label = QLabel("Imported / Classified: 0 / 0")
        self.kpi_failed_label = QLabel("Failed Intake Items: 0")

        self.refresh_health_btn = QPushButton("Check Backend Health")
        self.refresh_health_btn.clicked.connect(self.on_check_health)

        grid.addWidget(self.kpi_batch_label, 0, 0)
        grid.addWidget(self.kpi_backend_label, 0, 1)
        grid.addWidget(self.refresh_health_btn, 0, 2)
        grid.addWidget(self.kpi_imported_label, 1, 0)
        grid.addWidget(self.kpi_failed_label, 1, 1)

        excel_group = QGroupBox("Historical Excel (Up to 2026) & Annual Excel Reports (2027+)")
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
        self.report_year_spin.setRange(2027, 2050)
        self.report_year_spin.setValue(2027)
        self.export_report_btn = QPushButton("Export Yearly Excel Report")
        row2.addWidget(QLabel("Report Year (2027+):"))
        row2.addWidget(self.report_year_spin)
        row2.addWidget(self.export_report_btn)
        row2.addStretch(1)

        ex_layout.addLayout(row1)
        ex_layout.addLayout(row2)

        self.activity_log = QTextEdit()
        self.activity_log.setReadOnly(True)
        self.activity_log.setPlaceholderText("Recent batch, migration, and report activity...")

        layout.addWidget(kpi_group)
        layout.addWidget(excel_group)
        layout.addWidget(self.activity_log, 1)

        # Not built yet; these used to log fake "queued" messages (audit T2-7).
        for btn in (self.browse_legacy_btn, self.import_legacy_btn, self.export_report_btn):
            btn.setEnabled(False)
            btn.setToolTip("Not available yet")
        return page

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

