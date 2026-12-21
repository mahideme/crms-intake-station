"""Classification and Failed Intake screens: import a folder, sort files, AI suggestions."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ai_assistant import AIClassificationResult, classify_item_4_tasks
from crms_desktop.scan import CATEGORIES, _scan_and_prepare_folder
from crms_service_client import CRMSApiError
from intake_sync import IntakeItem

MANUAL_FLAG_REASON = "Flagged manually during classification"


class ClassificationView:
    """Mixed into CRMSIntakeStationWindow; uses its widgets and client."""

    def _build_classification_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        import_box = QGroupBox("Stage 1 — Import Folder (Originals Are Never Moved or Renamed on Import)")
        imp_layout = QHBoxLayout(import_box)

        self.import_area_edit = QLineEdit()
        self.import_area_edit.setPlaceholderText("Area code, e.g. ABY")
        self.import_area_edit.setMaximumWidth(80)
        self.import_source_combo = QComboBox()
        self.import_source_combo.addItems(["folder", "scanner", "usb_sd"])
        self.import_folder_btn = QPushButton("Import Folder...")
        self.batch_status_label = QLabel("Batch: None")

        imp_layout.addWidget(QLabel("Area:"))
        imp_layout.addWidget(self.import_area_edit)
        imp_layout.addWidget(QLabel("Source:"))
        imp_layout.addWidget(self.import_source_combo)
        imp_layout.addWidget(self.import_folder_btn)
        imp_layout.addWidget(self.batch_status_label, 1)

        classify_box = QGroupBox("Stage 2 — Classify Imported Documents (Shortcuts: 1–4)")
        cls_layout = QVBoxLayout(classify_box)

        filter_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter by filename...")
        self.category_filter_combo = QComboBox()
        self.category_filter_combo.addItems(["All"] + CATEGORIES)
        filter_row.addWidget(QLabel("Search:"))
        filter_row.addWidget(self.search_edit, 1)
        filter_row.addWidget(QLabel("Show:"))
        filter_row.addWidget(self.category_filter_combo)
        cls_layout.addLayout(filter_row)

        action_row = QHBoxLayout()
        self.btn_cat_1 = QPushButton("1: Child Photos")
        self.btn_cat_2 = QPushButton("2: Application Forms")
        self.btn_cat_3 = QPushButton("3: Account Books")
        self.btn_cat_4 = QPushButton("4: Education Information")
        self.btn_flag_failed = QPushButton("Flag Selected → Failed Intake")
        self.btn_ai_classify = QPushButton("Run AI (4 Tasks)")
        action_row.addWidget(self.btn_cat_1)
        action_row.addWidget(self.btn_cat_2)
        action_row.addWidget(self.btn_cat_3)
        action_row.addWidget(self.btn_cat_4)
        action_row.addWidget(self.btn_flag_failed)
        action_row.addWidget(self.btn_ai_classify)
        cls_layout.addLayout(action_row)

        self.counters_label = QLabel(
            "Total: 0 | Unclassified: 0 | Child Photos: 0 | Application Forms: 0 | "
            "Account Books: 0 | Education Information: 0 | Failed: 0"
        )
        self.counters_label.setWordWrap(True)
        cls_layout.addWidget(self.counters_label)

        self.thumb_grid = QListWidget()
        self.thumb_grid.setViewMode(QListWidget.IconMode)
        self.thumb_grid.setIconSize(QSize(120, 120))
        self.thumb_grid.setGridSize(QSize(155, 165))
        self.thumb_grid.setResizeMode(QListWidget.Adjust)
        self.thumb_grid.setSelectionMode(QListWidget.ExtendedSelection)
        self.thumb_grid.setMovement(QListWidget.Static)
        cls_layout.addWidget(self.thumb_grid, 1)

        layout.addWidget(import_box)
        layout.addWidget(classify_box, 1)

        self.import_folder_btn.clicked.connect(self.on_import_folder)
        self.search_edit.textChanged.connect(self._rebuild_thumb_grid)
        self.category_filter_combo.currentTextChanged.connect(self._rebuild_thumb_grid)
        self.btn_cat_1.clicked.connect(lambda: self._classify_selected("Child Photos"))
        self.btn_cat_2.clicked.connect(lambda: self._classify_selected("Application Forms"))
        self.btn_cat_3.clicked.connect(lambda: self._classify_selected("Account Books"))
        self.btn_cat_4.clicked.connect(lambda: self._classify_selected("Education Information"))
        self.btn_flag_failed.clicked.connect(self.on_flag_selected_failed)
        self.btn_ai_classify.clicked.connect(self.on_run_ai_classification)
        return page

    def _build_failed_intake_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(
            QLabel(
                "Quarantined items (corrupt/unreadable files, duplicates, or manually flagged items) "
                "stay isolated from clean batch processing until resolved."
            )
        )
        self.failed_list = QListWidget()
        layout.addWidget(self.failed_list, 1)

        btn_row = QHBoxLayout()
        self.requeue_failed_btn = QPushButton("Return Selected to Unclassified Queue")
        btn_row.addWidget(self.requeue_failed_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self.requeue_failed_btn.clicked.connect(self.on_requeue_failed)
        return page

    def on_import_folder(self) -> None:
        area = self.import_area_edit.text().strip().upper()
        if not area:
            QMessageBox.warning(self, "Area Required", "Enter the area code for this folder before importing.")
            return
        folder = QFileDialog.getExistingDirectory(
            self,
            "Select Incoming Photographs / Documents Folder",
            str(self._storage_root()),
        )
        if not folder:
            return
        year = int(self.active_year_spin.value())
        source_type = self.import_source_combo.currentText()
        cache_dir = str(self._storage_root() / "cache" / "thumbs")

        self.import_folder_btn.setEnabled(False)
        self.statusBar().showMessage(f"Scanning & hashing {folder} in background...")

        def run_import():
            batch_id: Optional[str] = self.active_batch_id
            batch_error = ""
            if not batch_id and self.session is not None:
                try:
                    batch_id = self.client.create_batch(area, "document_intake", year, source_type)["batch_id"]
                except Exception as exc:  # noqa: BLE001 - shown to the user below; import continues locally
                    batch_error = exc.detail if isinstance(exc, CRMSApiError) else str(exc)
            ready, failed = _scan_and_prepare_folder(folder, cache_dir)
            return batch_id, ready, failed, batch_error

        self.runner.run(
            fn=run_import,
            on_success=lambda res: self._on_import_finished(folder, res),
            on_error=self._on_error,
        )

    def _on_import_finished(
        self,
        folder: str,
        res: tuple,
    ) -> None:
        self.import_folder_btn.setEnabled(True)
        batch_id, ready, failed, batch_error = res
        if batch_error:
            self.activity_log.append(f"No batch created on the server ({batch_error}); upload will create one.")
        if batch_id:
            self.active_batch_id = str(batch_id)
            self.kpi_batch_label.setText(f"Active Batch: {self.active_batch_id}")
            self.batch_status_label.setText(f"Batch: {self.active_batch_id} | Source: {folder}")
        else:
            self.batch_status_label.setText(f"Local Intake | Source: {folder}")

        self.intake_items.extend(ready)
        self.failed_items.extend(failed)

        self._rebuild_thumb_grid()
        self._rebuild_failed_list()
        self._refresh_counters()

        msg = (
            f"Imported from '{folder}': {len(ready)} readable file(s), "
            f"{len(failed)} quarantined to Failed Intake (originals untouched)."
        )
        self.activity_log.append(msg)
        self.statusBar().showMessage(msg)

    def _classify_selected(self, category: str) -> None:
        if not self.pages["Classification"].isVisible():
            return
        selected_items = self.thumb_grid.selectedItems()
        if not selected_items:
            return
        ids = {lw_item.data(Qt.UserRole) for lw_item in selected_items}
        count = 0
        for item in self.intake_items:
            if item.item_id in ids:
                item.category = category
                count += 1
        self._rebuild_thumb_grid()
        self._refresh_counters()
        self.statusBar().showMessage(f"Assigned {count} item(s) to '{category}'")

    def on_flag_selected_failed(self) -> None:
        selected_items = self.thumb_grid.selectedItems()
        if not selected_items:
            return
        ids = {lw_item.data(Qt.UserRole) for lw_item in selected_items}
        kept: list[IntakeItem] = []
        moved = 0
        for item in self.intake_items:
            if item.item_id in ids:
                item.status = "failed"
                item.reason = MANUAL_FLAG_REASON
                self.failed_items.append(item)
                moved += 1
            else:
                kept.append(item)
        self.intake_items = kept
        self._rebuild_thumb_grid()
        self._rebuild_failed_list()
        self._refresh_counters()
        self.statusBar().showMessage(f"Moved {moved} item(s) to Failed Intake")

    def on_requeue_failed(self) -> None:
        selected = self.failed_list.selectedItems()
        if not selected:
            return
        ids = {lw_item.data(Qt.UserRole) for lw_item in selected}
        still_failed: list[IntakeItem] = []
        restored = 0
        for item in self.failed_items:
            # Only items someone flagged by hand: a file the scan found damaged stays damaged.
            if item.item_id in ids and item.reason == MANUAL_FLAG_REASON:
                item.status = "ready"
                item.reason = ""
                item.category = "Unclassified"
                self.intake_items.append(item)
                restored += 1
            else:
                still_failed.append(item)
        self.failed_items = still_failed
        self._rebuild_thumb_grid()
        self._rebuild_failed_list()
        self._refresh_counters()
        kept = len(ids) - restored
        note = f"; {kept} damaged file(s) stay here (scan them again)" if kept else ""
        self.statusBar().showMessage(f"Returned {restored} item(s) to the Unclassified queue{note}")

    def on_run_ai_classification(self) -> None:
        targets = self.thumb_grid.selectedItems()
        selected_ids = {lw.data(Qt.UserRole) for lw in targets} if targets else None
        items_to_run = [
            it for it in self.intake_items
            if (selected_ids is None and it.category == "Unclassified")
            or (selected_ids is not None and it.item_id in selected_ids)
        ]
        if not items_to_run:
            QMessageBox.information(self, "Nothing to Classify", "Select items or import unclassified items first.")
            return

        self.btn_ai_classify.setEnabled(False)
        self.statusBar().showMessage(f"Running 4-Task AI on {len(items_to_run)} item(s)...")

        def work() -> list[AIClassificationResult]:
            return [
                classify_item_4_tasks(it.item_id, it.source_path, it.filename, use_ocr=True)
                for it in items_to_run
            ]

        self.runner.run(
            fn=work,
            on_success=self._on_ai_classification_done,
            on_error=self._on_error,
        )

    def _on_ai_classification_done(self, results: list[AIClassificationResult]) -> None:
        self.btn_ai_classify.setEnabled(True)
        by_id = {r.item_id: r for r in results}
        updated = 0
        for it in self.intake_items:
            r = by_id.get(it.item_id)
            if r:
                it.category = r.suggested_category
                it.meta["ai_role"] = r.suggested_role
                it.meta["ai_digits"] = r.extracted_digits
                it.meta["ai_note"] = r.note
                updated += 1

        self._rebuild_thumb_grid()
        self._refresh_counters()
        msg = f"4-Task AI suggested categories for {updated} item(s) — review and adjust if needed."
        self.activity_log.append(msg)
        self.statusBar().showMessage(msg)

    def _rebuild_thumb_grid(self) -> None:
        self.thumb_grid.clear()
        query = self.search_edit.text().strip().lower()
        cat_filter = self.category_filter_combo.currentText()

        for item in self.intake_items:
            if query and query not in item.filename.lower():
                continue
            if cat_filter != "All" and item.category != cat_filter:
                continue

            tag = "[DUP] " if item.status == "duplicate" else ""
            label = f"{tag}{item.filename}\n[{item.category}]"
            lw_item = QListWidgetItem(label)
            lw_item.setData(Qt.UserRole, item.item_id)
            lw_item.setToolTip(
                f"File: {item.source_path}\nCategory: {item.category}\n"
                f"Size: {item.size_bytes} bytes | SHA-256: {item.sha256[:16]}..."
            )
            if item.thumb_path and Path(item.thumb_path).exists():
                lw_item.setIcon(QIcon(item.thumb_path))
            self.thumb_grid.addItem(lw_item)

    def _rebuild_failed_list(self) -> None:
        self.failed_list.clear()
        for item in self.failed_items:
            lw = QListWidgetItem(f"{item.filename} — {item.reason} ({item.source_path})")
            lw.setData(Qt.UserRole, item.item_id)
            self.failed_list.addItem(lw)

