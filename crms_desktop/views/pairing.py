"""Pair & Assign ID screen: match photos and forms to a child ID and confirm."""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QIntValidator, QPixmap
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ai_assistant import AIClassificationResult, classify_item_4_tasks
from crms_desktop.scan import _stem_key
from crms_desktop.widgets import ClickablePreviewLabel, FullResPairInspectorDialog
from intake_sync import IntakeItem, PairedChildRecord


class PairingView:
    """Mixed into CRMSIntakeStationWindow; uses its widgets and client."""

    def _build_pair_assign_page(self) -> QWidget:
        page = QWidget()
        main_layout = QHBoxLayout(page)

        left_widget = QWidget()
        left_widget.setMaximumWidth(340)
        left_panel = QVBoxLayout(left_widget)
        left_panel.setContentsMargins(0, 0, 0, 0)

        queue_box = QGroupBox("Child Records && Suggested Pairs")
        q_layout = QVBoxLayout(queue_box)

        q_btns = QHBoxLayout()
        self.suggest_pairs_btn = QPushButton("Suggest Pairs")
        self.ai_pair_btn = QPushButton("AI Read && Pair")
        self.new_pair_btn = QPushButton("+ New Record")
        self.upload_pairs_btn = QPushButton("Upload Confirmed Pairs")
        q_btns.addWidget(self.suggest_pairs_btn)
        q_btns.addWidget(self.ai_pair_btn)
        q_btns.addWidget(self.new_pair_btn)
        q_btns.addWidget(self.upload_pairs_btn)
        q_layout.addLayout(q_btns)


        self.pair_queue_list = QListWidget()
        q_layout.addWidget(self.pair_queue_list, 1)

        pool_box = QGroupBox("Unassigned Child Photos Pool")
        p_layout = QVBoxLayout(pool_box)
        self.child_photo_pool = QListWidget()
        self.child_photo_pool.setIconSize(QSize(56, 56))
        p_layout.addWidget(self.child_photo_pool, 1)

        assign_btns = QHBoxLayout()
        self.set_code_btn = QPushButton("Set Slot 1 (CODE)")
        self.set_portrait_btn = QPushButton("Set Slot 2 (PORTRAIT)")
        assign_btns.addWidget(self.set_code_btn)
        assign_btns.addWidget(self.set_portrait_btn)
        p_layout.addLayout(assign_btns)

        left_panel.addWidget(queue_box, 1)
        left_panel.addWidget(pool_box, 1)

        right_panel = QVBoxLayout()

        slots_box = QGroupBox("Stage 3 — Pair Child Photographs (Full-Res Previews; Double-Click to Inspect)")
        s_layout = QVBoxLayout(slots_box)

        zoom_row = QHBoxLayout()
        self.inspect_full_btn = QPushButton("Inspect Full-Res Side-by-Side")
        self.swap_slots_btn = QPushButton("Swap CODE ↔ PORTRAIT")
        self.clear_slots_btn = QPushButton("Clear Slots")
        self.zoom_slider = QSlider(Qt.Horizontal)
        self.zoom_slider.setRange(220, 520)
        self.zoom_slider.setValue(320)
        self.zoom_slider.setMaximumWidth(180)
        zoom_row.addWidget(self.inspect_full_btn)
        zoom_row.addWidget(self.swap_slots_btn)
        zoom_row.addWidget(self.clear_slots_btn)
        zoom_row.addStretch(1)
        zoom_row.addWidget(QLabel("Slot Size:"))
        zoom_row.addWidget(self.zoom_slider)
        s_layout.addLayout(zoom_row)

        pair_grid = QHBoxLayout()

        slot1_col = QVBoxLayout()
        self.slot1_title = QLabel("Slot 1: CODE Photo (Child Holding Code Card)")
        self.slot1_title.setStyleSheet("font-weight: bold;")
        self.slot1_preview = ClickablePreviewLabel("No CODE photo", on_double_click=self.on_open_full_inspector)
        self.slot1_preview.setAlignment(Qt.AlignCenter)
        self.slot1_preview.setMinimumSize(300, 300)
        self.slot1_preview.setToolTip("Double-click to open full-resolution side-by-side zoom inspector")
        self.slot1_preview.setStyleSheet("border: 1px solid #777; background: #1c1c1c; color: #ddd;")
        self.slot1_file_label = QLabel("File: None")
        self.slot1_file_label.setWordWrap(True)
        slot1_col.addWidget(self.slot1_title)
        slot1_col.addWidget(self.slot1_preview, 1)
        slot1_col.addWidget(self.slot1_file_label)

        slot2_col = QVBoxLayout()
        self.slot2_title = QLabel("Slot 2: PORTRAIT Photo (Child Portrait)")
        self.slot2_title.setStyleSheet("font-weight: bold;")
        self.slot2_preview = ClickablePreviewLabel("No PORTRAIT photo", on_double_click=self.on_open_full_inspector)
        self.slot2_preview.setAlignment(Qt.AlignCenter)
        self.slot2_preview.setMinimumSize(300, 300)
        self.slot2_preview.setToolTip("Double-click to open full-resolution side-by-side zoom inspector")
        self.slot2_preview.setStyleSheet("border: 1px solid #777; background: #1c1c1c; color: #ddd;")
        self.slot2_file_label = QLabel("File: None")
        self.slot2_file_label.setWordWrap(True)
        slot2_col.addWidget(self.slot2_title)
        slot2_col.addWidget(self.slot2_preview, 1)
        slot2_col.addWidget(self.slot2_file_label)

        pair_grid.addLayout(slot1_col, 1)
        pair_grid.addLayout(slot2_col, 1)
        s_layout.addLayout(pair_grid, 1)

        id_box = QGroupBox("Stage 4 — Assign Child ID (Locked Area Prefix + Numeric Digits Only)")
        id_layout = QVBoxLayout(id_box)

        id_row = QHBoxLayout()
        self.locked_prefix_edit = QLineEdit()
        self.locked_prefix_edit.setPlaceholderText("Area code, e.g. ABY")
        self.locked_prefix_edit.setReadOnly(True)
        self.locked_prefix_edit.setMaximumWidth(80)
        self.locked_prefix_edit.setStyleSheet("background: #ececec; font-weight: bold;")

        self.child_digits_edit = QLineEdit()
        self.child_digits_edit.setPlaceholderText("Enter digits only, e.g. 1582")
        self.child_digits_edit.setValidator(QIntValidator(1, 999999999, self))
        self.child_digits_edit.setMaximumWidth(180)

        self.use_filename_digits_btn = QPushButton("Use Filename Digits")
        self.preview_child_id_label = QLabel("Child ID: —")
        self.preview_child_id_label.setStyleSheet("font-weight: bold;")

        self.confirm_pair_btn = QPushButton("Confirm Pair && Next (Enter)")
        self.confirm_pair_btn.setDefault(True)

        id_row.addWidget(QLabel("Area Prefix:"))
        id_row.addWidget(self.locked_prefix_edit)
        id_row.addWidget(QLabel("+"))
        id_row.addWidget(self.child_digits_edit)
        id_row.addWidget(self.use_filename_digits_btn)
        id_row.addWidget(self.preview_child_id_label)
        id_row.addStretch(1)
        id_row.addWidget(self.confirm_pair_btn)
        id_layout.addLayout(id_row)

        self.pair_validation_label = QLabel("Select or suggest a pair to begin.")
        self.pair_validation_label.setWordWrap(True)
        id_layout.addWidget(self.pair_validation_label)

        right_panel.addWidget(slots_box, 1)
        right_panel.addWidget(id_box)

        main_layout.addWidget(left_widget)
        main_layout.addLayout(right_panel, 1)

        self.suggest_pairs_btn.clicked.connect(self.on_suggest_pairs)
        self.upload_pairs_btn.clicked.connect(self.on_upload_pairs)
        self.new_pair_btn.clicked.connect(self.on_new_pair_record)
        self.pair_queue_list.currentRowChanged.connect(self.on_select_pair_row)
        self.set_code_btn.clicked.connect(lambda: self.on_assign_pool_to_slot("code"))
        self.set_portrait_btn.clicked.connect(lambda: self.on_assign_pool_to_slot("portrait"))
        self.inspect_full_btn.clicked.connect(self.on_open_full_inspector)
        self.swap_slots_btn.clicked.connect(self.on_swap_slots)
        self.clear_slots_btn.clicked.connect(self.on_clear_slots)
        self.zoom_slider.valueChanged.connect(self._on_zoom_changed)
        self.child_digits_edit.textChanged.connect(self.on_digits_changed)
        self.use_filename_digits_btn.clicked.connect(self.on_use_filename_digits)
        self.child_digits_edit.returnPressed.connect(self.on_confirm_pair_and_next)
        self.confirm_pair_btn.clicked.connect(self.on_confirm_pair_and_next)
        self.ai_pair_btn.clicked.connect(self.on_ai_read_and_suggest_pairs)
        return page

    def on_ai_read_and_suggest_pairs(self) -> None:
        self._sync_pair_area_prefix_default()
        prefix = self.locked_prefix_edit.text().strip()
        used_ids = self._assigned_child_photo_ids()
        candidates = [
            it for it in self.intake_items
            if it.category == "Child Photos" and it.item_id not in used_ids
        ]
        if not candidates:
            QMessageBox.information(self, "No Child Photos", "Classify items as 'Child Photos' first.")
            return

        self.ai_pair_btn.setEnabled(False)
        self.statusBar().showMessage(f"Reading codes & comparing {len(candidates)} Child Photos...")

        def work() -> list[AIClassificationResult]:
            return [
                classify_item_4_tasks(it.item_id, it.source_path, it.filename, use_ocr=True)
                for it in candidates
            ]

        self.runner.run(
            fn=work,
            on_success=lambda res: self._on_ai_pair_suggestions_ready(prefix, candidates, res),
            on_error=self._on_error,
        )

    def _on_ai_pair_suggestions_ready(
        self,
        prefix: str,
        candidates: list[IntakeItem],
        results: list[AIClassificationResult],
    ) -> None:
        self.ai_pair_btn.setEnabled(True)
        res_map = {r.item_id: r for r in results}
        for it in candidates:
            r = res_map.get(it.item_id)
            if r:
                it.meta["ai_role"] = r.suggested_role
                it.meta["ai_digits"] = r.extracted_digits
                it.meta["ai_note"] = r.note

        groups: dict[str, list[IntakeItem]] = {}
        order: list[str] = []
        for it in candidates:
            digits = str(it.meta.get("ai_digits") or "")
            key = f"id:{digits}" if digits else f"stem:{_stem_key(it.filename) or it.item_id}"
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(it)

        created = 0
        for key in order:
            grp = groups[key]
            code_item: Optional[IntakeItem] = None
            portrait_item: Optional[IntakeItem] = None
            suggested_digits = ""

            for it in grp:
                d = str(it.meta.get("ai_digits") or "")
                role = str(it.meta.get("ai_role") or "")
                if d and not suggested_digits:
                    suggested_digits = d
                if role == "code" and code_item is None:
                    code_item = it
                elif role == "portrait" and portrait_item is None:
                    portrait_item = it

            for it in grp:
                if it.item_id not in {
                    code_item.item_id if code_item else "",
                    portrait_item.item_id if portrait_item else "",
                }:
                    if code_item is None:
                        code_item = it
                    elif portrait_item is None:
                        portrait_item = it

            # Only digits actually read from the code photo; never an invented number.
            digits_to_use = suggested_digits
            rec = PairedChildRecord(
                pair_id=str(uuid.uuid4()),
                area_prefix=prefix,
                child_number=digits_to_use,
                code_item_id=code_item.item_id if code_item else None,
                portrait_item_id=portrait_item.item_id if portrait_item else None,
                confirmed=False,
                suggested=True,
            )
            self.paired_records.append(rec)
            created += 1

        if self.current_pair_index < 0 and self.paired_records:
            self.current_pair_index = 0

        self._refresh_pair_pool()
        self._refresh_pair_ui()
        msg = f"AI suggested {created} pair(s) with code/role hints — verify and press Enter to confirm."
        self.activity_log.append(msg)
        self.statusBar().showMessage(msg)

    def _sync_pair_area_prefix_default(self) -> None:
        prefix = self.import_area_edit.text().strip().upper() or self.default_area_edit.text().strip().upper()
        self.locked_prefix_edit.setText(prefix)

    def _assigned_child_photo_ids(self) -> set[str]:
        used: set[str] = set()
        for rec in self.paired_records:
            if rec.code_item_id:
                used.add(rec.code_item_id)
            if rec.portrait_item_id:
                used.add(rec.portrait_item_id)
        return used

    def on_suggest_pairs(self) -> None:
        self._sync_pair_area_prefix_default()
        prefix = self.locked_prefix_edit.text().strip()
        used_ids = self._assigned_child_photo_ids()

        candidates = [
            it for it in self.intake_items
            if it.category == "Child Photos" and it.item_id not in used_ids
        ]
        if not candidates:
            self._refresh_pair_pool()
            self._refresh_pair_ui()
            self.statusBar().showMessage("No unassigned Child Photos available to suggest pairs")
            return

        by_key: dict[str, list[IntakeItem]] = {}
        order_keys: list[str] = []
        for it in candidates:
            k = _stem_key(it.filename) or it.item_id
            if k not in by_key:
                by_key[k] = []
                order_keys.append(k)
            by_key[k].append(it)

        created_count = 0
        for k in order_keys:
            group = by_key[k]
            code_item: Optional[IntakeItem] = None
            portrait_item: Optional[IntakeItem] = None
            leftovers: list[IntakeItem] = []

            for it in group:
                low = it.filename.lower()
                if "code" in low and code_item is None:
                    code_item = it
                elif "portrait" in low and portrait_item is None:
                    portrait_item = it
                else:
                    leftovers.append(it)

            for it in leftovers:
                if code_item is None:
                    code_item = it
                elif portrait_item is None:
                    portrait_item = it

            rec = PairedChildRecord(
                pair_id=str(uuid.uuid4()),
                area_prefix=prefix,
                child_number="",
                code_item_id=code_item.item_id if code_item else None,
                portrait_item_id=portrait_item.item_id if portrait_item else None,
                confirmed=False,
                suggested=True,
            )
            self.paired_records.append(rec)
            created_count += 1

        if self.current_pair_index < 0 and self.paired_records:
            self.current_pair_index = 0

        self._refresh_pair_pool()
        self._refresh_pair_ui()
        self.statusBar().showMessage(f"Suggested {created_count} pair record(s) — confirm each pair")

    def on_new_pair_record(self) -> None:
        self._sync_pair_area_prefix_default()
        prefix = self.locked_prefix_edit.text().strip()
        rec = PairedChildRecord(
            pair_id=str(uuid.uuid4()),
            area_prefix=prefix,
            child_number="",
            confirmed=False,
            suggested=False,
        )
        self.paired_records.append(rec)
        self.current_pair_index = len(self.paired_records) - 1
        self._refresh_pair_pool()
        self._refresh_pair_ui()
        self.child_digits_edit.setFocus()

    def on_select_pair_row(self, row: int) -> None:
        if 0 <= row < len(self.paired_records):
            self.current_pair_index = row
            self._refresh_pair_ui()

    def on_assign_pool_to_slot(self, slot: str) -> None:
        rec = self._current_pair()
        if not rec:
            self.on_new_pair_record()
            rec = self._current_pair()
            if not rec:
                return
        sel = self.child_photo_pool.currentItem()
        if not sel:
            QMessageBox.information(self, "Select Photo", "Pick a photo from the Child Photos pool first.")
            return
        item_id = sel.data(Qt.UserRole)
        if slot == "code":
            if rec.portrait_item_id == item_id:
                rec.portrait_item_id = None
            rec.code_item_id = item_id
        else:
            if rec.code_item_id == item_id:
                rec.code_item_id = None
            rec.portrait_item_id = item_id
        rec.confirmed = False
        self._refresh_pair_pool()
        self._refresh_pair_ui()

    def on_open_full_inspector(self) -> None:
        rec = self._current_pair()
        if not rec:
            QMessageBox.information(self, "No Active Pair", "Select or create a pair record first.")
            return
        dlg = FullResPairInspectorDialog(
            parent=self,
            child_id_label=rec.child_id or f"{rec.area_prefix}<?>",
            code_item=self._find_item(rec.code_item_id),
            portrait_item=self._find_item(rec.portrait_item_id),
        )
        dlg.exec()

    def on_use_filename_digits(self) -> None:
        rec = self._current_pair()
        if not rec:
            return
        code_item = self._find_item(rec.code_item_id)
        portrait_item = self._find_item(rec.portrait_item_id)
        prefix = rec.area_prefix.upper()
        for cand in (code_item, portrait_item):
            if cand:
                # Only "<AREA><digits>..." names: digits in a camera name (IMG_0001) are not a child ID.
                m = re.match(rf"{re.escape(prefix)}[ _-]?(\d+)", Path(cand.filename).stem.upper()) if prefix else None
                if m:
                    digits = str(int(m.group(1)))
                    self.child_digits_edit.setText(digits)
                    self.statusBar().showMessage(f"Extracted digits '{digits}' from {cand.filename}")
                    return
        QMessageBox.information(self, "No Child ID in the file names",
                                f"Neither file name starts with the area code {prefix or '(none)'} and a number. "
                                "Read the number on the code card and type it.")

    def on_swap_slots(self) -> None:
        rec = self._current_pair()
        if not rec:
            return
        rec.code_item_id, rec.portrait_item_id = rec.portrait_item_id, rec.code_item_id
        rec.confirmed = False
        self._refresh_pair_ui()

    def on_clear_slots(self) -> None:
        rec = self._current_pair()
        if not rec:
            return
        rec.code_item_id = None
        rec.portrait_item_id = None
        rec.confirmed = False
        self._refresh_pair_pool()
        self._refresh_pair_ui()

    def _on_zoom_changed(self, value: int) -> None:
        self.slot1_preview.setMinimumSize(value, value)
        self.slot2_preview.setMinimumSize(value, value)
        self._refresh_pair_ui()

    def on_digits_changed(self, text: str) -> None:
        digits_only = re.sub(r"\D", "", text)
        if digits_only != text:
            self.child_digits_edit.setText(digits_only)
            return
        rec = self._current_pair()
        if rec:
            rec.child_number = digits_only
            rec.confirmed = False
            self._update_pair_validation_ui(rec)
            self._refresh_pair_queue_labels(select_current=False)

    def _validate_pair(self, rec: PairedChildRecord) -> tuple[bool, str]:
        if not rec.area_prefix:
            return False, "Enter the area code first."
        digits = re.sub(r"\D", "", rec.child_number)
        if not digits:
            return False, "Enter numeric digits only for Child ID."
        candidate_id = f"{rec.area_prefix}{digits}"
        for other in self.paired_records:
            if other.pair_id != rec.pair_id and other.child_id == candidate_id:
                return False, f"Duplicate Child ID '{candidate_id}' already used in this batch."
        if not rec.code_item_id or not rec.portrait_item_id:
            return False, "Both Slot 1 (CODE) and Slot 2 (PORTRAIT) photos are required."
        return True, f"Valid record ready: {candidate_id} (CODE + PORTRAIT paired)."

    def _update_pair_validation_ui(self, rec: Optional[PairedChildRecord]) -> None:
        if not rec:
            self.preview_child_id_label.setText("Child ID: —")
            self.pair_validation_label.setText("Select or suggest a pair to begin.")
            return
        digits = re.sub(r"\D", "", rec.child_number)
        self.preview_child_id_label.setText(f"Child ID: {rec.area_prefix}{digits}" if digits else "Child ID: —")
        ok, msg = self._validate_pair(rec)
        prefix_state = "CONFIRMED" if rec.confirmed else ("SUGGESTED" if rec.suggested else "DRAFT")
        self.pair_validation_label.setText(f"[{prefix_state}] {msg}")

    def on_confirm_pair_and_next(self) -> None:
        rec = self._current_pair()
        if not rec:
            return
        digits = re.sub(r"\D", "", self.child_digits_edit.text())
        rec.child_number = digits
        ok, msg = self._validate_pair(rec)
        if not ok:
            QMessageBox.warning(self, "Cannot Confirm Pair", msg)
            return
        if self.session is None:
            QMessageBox.warning(
                self,
                "Sign In Required",
                "Sign in first, so the Child ID can be checked against the registry.",
            )
            return

        child_id = rec.child_id
        pair_id = rec.pair_id
        self.confirm_pair_btn.setEnabled(False)
        self.statusBar().showMessage(f"Checking {child_id} in the registry...")
        self.runner.run(
            fn=lambda: self.client.lookup_child(child_id),
            on_success=lambda found: self._on_child_lookup_done(pair_id, child_id, found),
            on_error=self._on_child_lookup_failed,
        )

    def _on_child_lookup_failed(self, exc: Exception) -> None:
        self.confirm_pair_btn.setEnabled(True)
        self._on_error(exc)

    def _on_child_lookup_done(self, pair_id: str, child_id: str, found: Optional[dict[str, Any]]) -> None:
        self.confirm_pair_btn.setEnabled(True)
        rec = next((r for r in self.paired_records if r.pair_id == pair_id), None)
        if rec is None or rec.child_id != child_id:
            # The pair was edited or removed while the lookup ran; let the user confirm again.
            return
        if not found:
            QMessageBox.warning(
                self,
                "Unknown Child ID",
                f"{child_id} is not in the registry for your regions.\n\n"
                "Check the digits against the code photo. A new child has to be "
                "registered before their photos can be confirmed.",
            )
            self.statusBar().showMessage(f"{child_id} not found in the registry")
            return
        rec.child_name = str(found.get("full_name") or "")
        self._mark_pair_confirmed(rec)

    def _mark_pair_confirmed(self, rec: PairedChildRecord) -> None:
        rec.confirmed = True
        self._refresh_pair_queue_labels(select_current=False)
        self._refresh_counters()
        name = f" ({rec.child_name})" if rec.child_name else ""
        self.statusBar().showMessage(f"Confirmed {rec.child_id}{name}")

        for offset in range(1, len(self.paired_records) + 1):
            idx = (self.current_pair_index + offset) % len(self.paired_records)
            if not self.paired_records[idx].confirmed:
                self.current_pair_index = idx
                self._refresh_pair_ui()
                self.child_digits_edit.setFocus()
                self.child_digits_edit.selectAll()
                return

        self._update_pair_validation_ui(rec)

    def _render_slot_image(
        self, label_widget: QLabel, file_label: QLabel, item: Optional[IntakeItem], empty_text: str
    ) -> None:
        if not item:
            label_widget.setPixmap(QPixmap())
            label_widget.setText(empty_text)
            file_label.setText("File: None")
            return
        # Always render from full-resolution source image for clear code reading
        img_source = item.source_path if Path(item.source_path).exists() else item.thumb_path
        pm = QPixmap(img_source)
        if pm.isNull():
            label_widget.setPixmap(QPixmap())
            label_widget.setText(f"Preview unavailable:\n{item.filename}")
            file_label.setText(f"File: {item.filename} (Unreadable)")
            return
        file_label.setText(f"File: {item.filename} ({pm.width()}x{pm.height()} px)")
        target_size = label_widget.size() - QSize(12, 12)
        if target_size.width() > 20 and target_size.height() > 20:
            pm = pm.scaled(target_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        label_widget.setPixmap(pm)

    def _refresh_pair_pool(self) -> None:
        self.child_photo_pool.clear()
        used = self._assigned_child_photo_ids()
        for it in self.intake_items:
            if it.category == "Child Photos" and it.item_id not in used:
                lw = QListWidgetItem(it.filename)
                lw.setData(Qt.UserRole, it.item_id)
                if it.thumb_path and Path(it.thumb_path).exists():
                    lw.setIcon(QIcon(it.thumb_path))
                self.child_photo_pool.addItem(lw)

    def _refresh_pair_queue_labels(self, select_current: bool = True) -> None:
        self.pair_queue_list.blockSignals(True)
        self.pair_queue_list.clear()
        for rec in self.paired_records:
            cid = rec.child_id or f"{rec.area_prefix}<?>"
            mark = "[OK]" if rec.confirmed else ("[SUG]" if rec.suggested else "[...]")
            has_c = "C" if rec.code_item_id else "-"
            has_p = "P" if rec.portrait_item_id else "-"
            lw = QListWidgetItem(f"{mark} {cid}  ({has_c}/{has_p})")
            self.pair_queue_list.addItem(lw)
        if select_current and 0 <= self.current_pair_index < len(self.paired_records):
            self.pair_queue_list.setCurrentRow(self.current_pair_index)
        self.pair_queue_list.blockSignals(False)

    def _refresh_pair_ui(self) -> None:
        self._refresh_pair_queue_labels(select_current=True)
        rec = self._current_pair()
        if not rec:
            self.locked_prefix_edit.setText(self.import_area_edit.text().strip().upper())
            self.child_digits_edit.clear()
            self._render_slot_image(self.slot1_preview, self.slot1_file_label, None, "No CODE photo")
            self._render_slot_image(self.slot2_preview, self.slot2_file_label, None, "No PORTRAIT photo")
            self._update_pair_validation_ui(None)
            return

        self.locked_prefix_edit.setText(rec.area_prefix)
        self.child_digits_edit.blockSignals(True)
        self.child_digits_edit.setText(rec.child_number)
        self.child_digits_edit.blockSignals(False)

        self._render_slot_image(
            self.slot1_preview,
            self.slot1_file_label,
            self._find_item(rec.code_item_id),
            "No CODE photo",
        )
        self._render_slot_image(
            self.slot2_preview,
            self.slot2_file_label,
            self._find_item(rec.portrait_item_id),
            "No PORTRAIT photo",
        )
        self._update_pair_validation_ui(rec)

