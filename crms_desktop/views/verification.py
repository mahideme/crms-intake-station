"""Verify Photos screen (audit T3-2, T3-3): this year's photo next to earlier ones, synced zoom/pan/rotate.

A person decides every time; nothing here compares faces automatically.
"""

from datetime import date
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap, QTransform
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

OUTCOMES = [("Match", "match"), ("Not the same child", "mismatch"), ("Photo unclear", "unclear_photo"),
            ("Wrong document", "wrong_document")]
PANES = [("current", "This year"), ("previous", "Last photo on file"), ("first", "First photo on file")]


class SyncedImageView(QGraphicsView):
    """One photo pane; panning one pane pans the others (zoom and rotation are set for all at once)."""

    def __init__(self) -> None:
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.partners: list["SyncedImageView"] = []
        self._syncing = False
        self.horizontalScrollBar().valueChanged.connect(lambda v: self._sync("h", v))
        self.verticalScrollBar().valueChanged.connect(lambda v: self._sync("v", v))

    def show_image(self, data: bytes | None) -> None:
        self.scene().clear()
        if data:
            pm = QPixmap()
            pm.loadFromData(data)
            self.scene().addItem(QGraphicsPixmapItem(pm))
            self.setSceneRect(pm.rect())
        else:
            self.scene().addText("No photo")

    def _sync(self, axis: str, value: int) -> None:
        if self._syncing:
            return
        for p in self.partners:
            p._syncing = True
            (p.horizontalScrollBar() if axis == "h" else p.verticalScrollBar()).setValue(value)
            p._syncing = False


class VerificationView:
    """Mixed into CRMSIntakeStationWindow; uses its client, runner and status bar."""

    def _build_verification_page(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)

        bar = QHBoxLayout()
        self.verify_area_edit = QLineEdit()
        self.verify_area_edit.setPlaceholderText("Area code")
        self.verify_year_spin = QSpinBox()
        self.verify_year_spin.setRange(2000, 2100)
        self.verify_year_spin.setValue(date.today().year)
        self.verify_state_combo = QComboBox()
        self.verify_state_combo.addItem("To verify", "to_verify")
        self.verify_state_combo.addItem("Failed (needs new photo)", "failed")
        load = QPushButton("Load list")
        load.clicked.connect(self.on_load_verification_queue)
        for w in (QLabel("Area"), self.verify_area_edit, QLabel("Year"), self.verify_year_spin,
                  self.verify_state_combo, load):
            bar.addWidget(w)
        bar.addStretch(1)
        root.addLayout(bar)

        body = QHBoxLayout()
        self.verify_list = QListWidget()
        self.verify_list.setMaximumWidth(260)
        self.verify_list.currentItemChanged.connect(lambda cur, _prev: self.on_select_verification(cur))
        body.addWidget(self.verify_list)

        right = QVBoxLayout()
        self.verify_mode_label = QLabel("Choose a child on the left.")
        right.addWidget(self.verify_mode_label)
        panes = QHBoxLayout()
        self.verify_views: dict[str, SyncedImageView] = {}
        self.verify_boxes: dict[str, QGroupBox] = {}
        for key, title in PANES:
            box = QGroupBox(title)
            self.verify_boxes[key] = box
            lay = QVBoxLayout(box)
            view = SyncedImageView()
            lay.addWidget(view)
            panes.addWidget(box)
            self.verify_views[key] = view
        for v in self.verify_views.values():
            v.partners = [o for o in self.verify_views.values() if o is not v]
        right.addLayout(panes, 1)

        tools = QHBoxLayout()
        for text, fn in (("Zoom in", lambda: self._verify_zoom(1.25)), ("Zoom out", lambda: self._verify_zoom(0.8)),
                         ("Rotate", lambda: self._verify_rotate(90)), ("Fit", self._verify_fit)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            tools.addWidget(b)
        tools.addStretch(1)
        right.addLayout(tools)

        decide = QHBoxLayout()
        self.verify_note_edit = QLineEdit()
        self.verify_note_edit.setPlaceholderText("Note (required unless Match)")
        decide.addWidget(self.verify_note_edit, 1)
        self.verify_outcome_buttons = []
        for text, value in OUTCOMES:
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, v=value: self.on_record_verification(v))
            decide.addWidget(b)
            self.verify_outcome_buttons.append(b)
        self.verify_reupload_btn = QPushButton("Upload new photo...")
        self.verify_reupload_btn.clicked.connect(self.on_reupload_photo)
        decide.addWidget(self.verify_reupload_btn)
        right.addLayout(decide)
        body.addLayout(right, 1)
        root.addLayout(body, 1)
        self._verify_scale, self._verify_angle = 1.0, 0
        return page

    # --- view transforms, applied to all panes together ---

    def _verify_apply(self) -> None:
        t = QTransform().rotate(self._verify_angle).scale(self._verify_scale, self._verify_scale)
        for v in self.verify_views.values():
            v.setTransform(t)

    def _verify_zoom(self, factor: float) -> None:
        self._verify_scale = max(0.05, min(20.0, self._verify_scale * factor))
        self._verify_apply()

    def _verify_rotate(self, degrees: int) -> None:
        self._verify_angle = (self._verify_angle + degrees) % 360
        self._verify_apply()

    def _verify_fit(self) -> None:
        self._verify_scale, self._verify_angle = 1.0, 0
        self._verify_apply()
        for v in self.verify_views.values():
            v.fitInView(v.sceneRect(), Qt.KeepAspectRatio)

    # --- list, comparison, decision, re-upload ---

    def _verify_selected(self):
        item = self.verify_list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _verify_set_role(self, role: str) -> None:
        """Employees may only send a new photo for a failed child-year; the comparison is for organizers."""
        self._verify_upload_only = role == "employee"
        if self._verify_upload_only:
            self.verify_state_combo.setCurrentIndex(self.verify_state_combo.findData("failed"))
        self.verify_state_combo.setEnabled(not self._verify_upload_only)
        for b in self.verify_outcome_buttons:
            b.setVisible(not self._verify_upload_only)
        self.verify_note_edit.setVisible(not self._verify_upload_only)

    def on_load_verification_queue(self) -> None:
        area = self.verify_area_edit.text().strip().upper()
        if not area:
            QMessageBox.warning(self, "Missing area", "Enter an area code.")
            return
        year, state = self.verify_year_spin.value(), self.verify_state_combo.currentData()
        failed_mode = state == "failed"
        for b in self.verify_outcome_buttons:
            b.setEnabled(not failed_mode)
        self.verify_reupload_btn.setEnabled(failed_mode)
        self.runner.run(fn=lambda: self.client.verification_queue(area, year, state),
                        on_success=self._on_verification_queue, on_error=self._on_error)

    def _on_verification_queue(self, rows: list) -> None:
        self.verify_list.clear()
        for r in rows:
            label = r["child_id"] + (f"  [{r['badge']}]" if r.get("badge") else "")
            if r.get("last_outcome") and not r.get("badge"):
                label += f"  ({r['last_outcome']}: {r.get('last_note') or ''})"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, (r["child_id"], r["reporting_year"]))
            self.verify_list.addItem(item)
        self.statusBar().showMessage(f"{len(rows)} child-years")

    def _verify_reset(self) -> None:
        """Nothing shown, nothing to decide: used on every new selection until its photos arrive."""
        self._verify_shown = None  # (child_id, year, doc_id of this year's photo)
        for view in self.verify_views.values():
            view.show_image(None)
        for b in self.verify_outcome_buttons:
            b.setEnabled(False)
        self.verify_mode_label.setText("Loading...")

    def on_select_verification(self, item) -> None:
        self._verify_reset()
        if item is None:
            return
        child_id, year = item.data(Qt.UserRole)
        if getattr(self, "_verify_upload_only", False):
            self.verify_mode_label.setText(f"{child_id} {year}: needs a new photo. Press Upload new photo.")
            self.verify_reupload_btn.setEnabled(True)
            return

        def load():
            comp = self.client.get_comparison(child_id, year)
            images = {k: (self.client.get_preview_bytes(comp[k]["doc_id"], size=1024) if comp.get(k) else None)
                      for k, _ in PANES}
            return comp, images

        def failed(exc: Exception) -> None:
            self.verify_mode_label.setText("Couldn't load this child's photos.")
            self._on_error(exc)

        self.runner.run(fn=load, on_success=self._on_comparison, on_error=failed)

    def _on_comparison(self, result) -> None:
        comp, images = result
        if self._verify_selected() != (comp["child_id"], comp["reporting_year"]):
            return  # a slow load for a child that is no longer selected
        current = comp.get("current")
        self._verify_shown = (comp["child_id"], comp["reporting_year"], current["doc_id"] if current else None)
        can_decide = current is not None and self.verify_state_combo.currentData() != "failed"
        for b in self.verify_outcome_buttons:
            b.setEnabled(can_decide)
        for key, view in self.verify_views.items():
            view.show_image(images[key])
            warnings = ((comp.get(key) or {}).get("quality") or {}).get("warnings") or []
            title = dict(PANES)[key]
            self.verify_boxes[key].setTitle(f"{title}  (check: {', '.join(warnings)})" if warnings else title)
        self.verify_mode_label.setText(f"{comp['child_id']} {comp['reporting_year']}: {comp['mode']} comparison, "
                                       f"{len(comp['decisions'])} earlier decision(s)")
        self._verify_fit()

    def on_record_verification(self, outcome: str) -> None:
        shown = getattr(self, "_verify_shown", None)
        if not shown or shown[:2] != self._verify_selected() or not shown[2]:
            return
        note = self.verify_note_edit.text().strip()
        if outcome != "match" and not note:
            QMessageBox.warning(self, "Note needed", "Say what is wrong before recording this outcome.")
            return
        child_id, year, photo_id = shown
        self._verify_reset()  # one click, one decision
        self.runner.run(fn=lambda: self.client.record_verification(child_id, year, outcome, photo_id, note),
                        on_success=self._on_verification_saved, on_error=self._on_verification_error)

    def on_reupload_photo(self) -> None:
        sel = self._verify_selected()
        if not sel:
            return
        path, _ = QFileDialog.getOpenFileName(self, "New photo", "", "Images (*.jpg *.jpeg *.png *.tif *.tiff)")
        if not path:
            return
        child_id, year = sel
        self.runner.run(fn=lambda: self.client.reupload_photo(child_id, year, Path(path)),
                        on_success=self._on_verification_saved, on_error=self._on_error)

    def _on_verification_error(self, exc: Exception) -> None:
        self._on_error(exc)
        self.on_select_verification(self.verify_list.currentItem())  # reload the photos, buttons work again

    def _on_verification_saved(self, res: dict) -> None:
        self.verify_note_edit.clear()
        self.statusBar().showMessage(f"Saved: now {res.get('data_status')}")
        self.on_load_verification_queue()
