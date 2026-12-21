"""Batches screen (organizers): finish a batch and give it to an employee.
My work screen (employees): one child at a time, with the photos, then Done or Problem."""

from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

PROBLEMS = [
    "Photo is blurred or too dark",
    "Wrong child in the photo",
    "Code card can't be read",
    "Photo is missing",
    "Other (say what below)",
]


def batch_step(row: dict[str, Any]) -> str:
    """Where a batch is, in the words staff use."""
    done = row["children_done"] + row["children_failed"]
    total = done + row["children_pending"]
    if row["stage"] == "Draft":
        return "Adding photos"
    if row["stage"] == "Confirmed":
        return "Ready to give to staff"
    if row.get("work_status") == "Completed":
        return f"Finished by {row.get('assigned_to') or '?'}"
    return f"With {row.get('assigned_to') or '?'}: {done} of {total} done"


class BatchesView:
    """Mixed into CRMSIntakeStationWindow; uses its widgets and client."""

    # --- organizers: Batches ---

    def _build_batches_page(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        bar = QHBoxLayout()
        self.batches_area_edit = QLineEdit()
        self.batches_area_edit.setPlaceholderText("Area code")
        self.batches_area_edit.setMaximumWidth(120)
        show = QPushButton("Show batches")
        show.clicked.connect(self.on_load_batches)
        for w in (QLabel("Area"), self.batches_area_edit, show):
            bar.addWidget(w)
        bar.addStretch(1)
        root.addLayout(bar)
        root.addWidget(QLabel("1. Add photos on Classification and Pair & Assign ID.   2. Finish the batch here.   "
                              "3. Give it to an employee."))

        self.batches_table = QTableWidget(0, 5)
        self.batches_table.setHorizontalHeaderLabels(["Started", "Year", "Where it is", "Photos", "Children"])
        self.batches_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.batches_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.batches_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.batches_table.horizontalHeader().setStretchLastSection(True)
        self.batches_table.itemSelectionChanged.connect(self._on_batch_selected)
        root.addWidget(self.batches_table, 1)

        actions = QHBoxLayout()
        self.batch_finish_btn = QPushButton("Finish adding photos")
        self.batch_finish_btn.clicked.connect(self.on_finish_batch)
        self.batch_employee_combo = QComboBox()
        self.batch_employee_combo.setMinimumWidth(220)
        self.batch_give_btn = QPushButton("Give to this employee")
        self.batch_give_btn.clicked.connect(self.on_give_batch)
        actions.addWidget(self.batch_finish_btn)
        actions.addSpacing(24)
        actions.addWidget(QLabel("Employee:"))
        actions.addWidget(self.batch_employee_combo)
        actions.addWidget(self.batch_give_btn)
        actions.addStretch(1)
        root.addLayout(actions)
        self.batch_hint_label = QLabel("Choose a batch.")
        root.addWidget(self.batch_hint_label)
        self._batches: list[dict[str, Any]] = []
        self._on_batch_selected()
        return page

    def on_load_batches(self) -> None:
        area = self.batches_area_edit.text().strip().upper()
        if not area:
            QMessageBox.warning(self, "Missing area", "Enter an area code.")
            return

        def load():
            return self.client.list_batches(area), self.client.area_employees(area)

        self.runner.run(fn=load, on_success=self._on_batches, on_error=self._on_error)

    def _on_batches(self, res) -> None:
        rows, employees = res
        self._batches = rows
        t = self.batches_table
        t.setRowCount(len(rows))
        for i, r in enumerate(rows):
            photos = f"{r['docs_confirmed']} ready" + (f", {r['docs_unconfirmed']} not checked"
                                                        if r["docs_unconfirmed"] else "")
            total = r["children_done"] + r["children_failed"] + r["children_pending"]
            children = f"{r['children_done']} done, {r['children_failed']} with a problem" if total else ""
            values = [str(r["created_at"])[:10], str(r["reporting_year"]), batch_step(r), photos, children]
            for j, v in enumerate(values):
                t.setItem(i, j, QTableWidgetItem(v))
        t.resizeColumnsToContents()
        self.batch_employee_combo.clear()
        for e in employees:
            self.batch_employee_combo.addItem(e["full_name"], e["user_id"])
        self._on_batch_selected()
        note, self._batch_note = getattr(self, "_batch_note", ""), ""
        self.statusBar().showMessage(note or f"{len(rows)} batches")

    def _selected_batch(self) -> Optional[dict[str, Any]]:
        rows = self.batches_table.selectionModel().selectedRows() if self.batches_table.selectionModel() else []
        return self._batches[rows[0].row()] if rows and rows[0].row() < len(self._batches) else None

    def _on_batch_selected(self) -> None:
        b = self._selected_batch()
        stage = b["stage"] if b else None
        self.batch_finish_btn.setEnabled(stage == "Draft")
        self.batch_give_btn.setEnabled(stage == "Confirmed" and self.batch_employee_combo.count() > 0)
        if b is None:
            self.batch_hint_label.setText("Choose a batch.")
        elif stage == "Draft":
            self.batch_hint_label.setText("When all photos of this batch are in, press Finish adding photos.")
        elif stage == "Confirmed" and self.batch_employee_combo.count() == 0:
            self.batch_hint_label.setText("No active employee works in this area. Ask your admin to add one.")
        elif stage == "Confirmed":
            self.batch_hint_label.setText("Choose an employee and press Give to this employee.")
        else:
            self.batch_hint_label.setText(batch_step(b))

    def on_finish_batch(self) -> None:
        b = self._selected_batch()
        if not b or b["stage"] != "Draft":
            return
        if b["docs_confirmed"] == 0:
            QMessageBox.warning(self, "Finish batch", "This batch has no checked photos yet.")
            return
        acknowledge = False
        if b["docs_unconfirmed"]:
            answer = QMessageBox.question(
                self, "Finish batch",
                f"{b['docs_unconfirmed']} photo(s) in this batch were not checked against a child. "
                "They will be left out.\n\nFinish the batch without them?")
            if answer != QMessageBox.Yes:
                return
            acknowledge = True
        bid = b["batch_id"]
        self.runner.run(fn=lambda: self.client.confirm_batch(bid, acknowledge_issues=acknowledge),
                        on_success=lambda _: self._after_batch_change("Batch finished. Now give it to an employee."),
                        on_error=self._on_error)

    def on_give_batch(self) -> None:
        b = self._selected_batch()
        emp_id = self.batch_employee_combo.currentData()
        if not b or b["stage"] != "Confirmed" or not emp_id:
            return
        name = self.batch_employee_combo.currentText()
        bid = b["batch_id"]
        self.runner.run(fn=lambda: self.client.distribute_batch(bid, emp_id),
                        on_success=lambda _: self._after_batch_change(f"Batch given to {name}."),
                        on_error=self._on_error)

    def _after_batch_change(self, message: str) -> None:
        self._batch_note = message  # shown once the list has reloaded
        self.activity_log.append(message)
        self.on_load_batches()

    # --- employees: My work ---

    def _build_my_work_page(self) -> QWidget:
        page = QWidget()
        root = QHBoxLayout(page)

        left = QVBoxLayout()
        left.addWidget(QLabel("Batches given to you"))
        self.work_batches_list = QListWidget()
        self.work_batches_list.currentItemChanged.connect(lambda cur, _prev: self.on_open_work_batch(cur))
        left.addWidget(self.work_batches_list, 1)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.on_load_my_batches)
        left.addWidget(refresh)
        root.addLayout(left, 1)

        right = QVBoxLayout()
        self.work_child_label = QLabel("Choose a batch on the left.")
        self.work_child_label.setStyleSheet("font-size: 20px; font-weight: bold;")
        right.addWidget(self.work_child_label)
        photos = QHBoxLayout()
        self.work_photo_labels = []
        for _ in range(2):
            box = QGroupBox()
            box_layout = QVBoxLayout(box)
            label = QLabel()
            label.setAlignment(Qt.AlignCenter)
            label.setMinimumSize(320, 320)
            box_layout.addWidget(label)
            photos.addWidget(box, 1)
            self.work_photo_labels.append((box, label))
        right.addLayout(photos, 1)

        self.work_done_btn = QPushButton("Done: the photos are right")
        self.work_done_btn.setMinimumHeight(44)
        self.work_done_btn.clicked.connect(lambda: self.on_finish_work_child("done"))
        right.addWidget(self.work_done_btn)
        problem = QHBoxLayout()
        self.work_problem_combo = QComboBox()
        self.work_problem_combo.addItems(PROBLEMS)
        self.work_problem_note = QLineEdit()
        self.work_problem_note.setPlaceholderText("More detail (needed for Other)")
        self.work_problem_btn = QPushButton("Report a problem")
        self.work_problem_btn.clicked.connect(lambda: self.on_finish_work_child("failed"))
        problem.addWidget(self.work_problem_combo)
        problem.addWidget(self.work_problem_note, 1)
        problem.addWidget(self.work_problem_btn)
        right.addLayout(problem)
        root.addLayout(right, 3)

        self._work_batch_id: Optional[str] = None
        self._work_item: Optional[dict[str, Any]] = None
        self._show_work_child(None)
        return page

    def on_load_my_batches(self) -> None:
        self.runner.run(fn=self.client.my_batches, on_success=self._on_my_batches, on_error=self._on_error)

    def _on_my_batches(self, rows: list) -> None:
        keep = self._work_batch_id
        self.work_batches_list.blockSignals(True)
        self.work_batches_list.clear()
        rows = [r for r in rows if r["children_pending"]]  # nothing left to do: not shown
        for r in rows:
            done = r["children_done"] + r["children_failed"]
            total = done + r["children_pending"]
            item = QListWidgetItem(f"{r['area_code']} {r['reporting_year']}  ·  {done} of {total} done")
            item.setData(Qt.UserRole, r["batch_id"])
            self.work_batches_list.addItem(item)
            if r["batch_id"] == keep:
                self.work_batches_list.setCurrentItem(item)
        self.work_batches_list.blockSignals(False)
        if not rows:
            self._work_batch_id = None
            self._show_work_child(None, "Nothing to do right now. New batches appear here when an organizer "
                                        "gives you one.")
        self.statusBar().showMessage(f"{len(rows)} batch(es) to work on")

    def on_open_work_batch(self, item: Optional[QListWidgetItem]) -> None:
        if item is None:
            return
        self._work_batch_id = item.data(Qt.UserRole)
        self._load_next_child()

    def _load_next_child(self) -> None:
        bid = self._work_batch_id
        if not bid:
            return
        self._show_work_child(None, "Loading…")

        def load():
            nxt = self.client.get_next_child(bid)
            if nxt.get("completed_all_children"):
                return nxt, None, []
            child = self.client.lookup_child(nxt["child_id"])
            images = [(d["doc_type"], self.client.get_preview_bytes(d["doc_id"], size=600))
                      for d in nxt.get("documents", [])[:2]]
            return nxt, child, images

        self.runner.run(fn=load, on_success=self._on_next_child, on_error=self._on_error)

    def _on_next_child(self, res) -> None:
        nxt, child, images = res
        if nxt.get("completed_all_children"):
            self._show_work_child(None, "All children in this batch are done. Thank you!")
            self.on_load_my_batches()
            return
        self._work_item = nxt
        name = (child or {}).get("full_name") or ""
        self._show_work_child(f"{nxt['child_id']}  {name}", images=images)

    def _show_work_child(self, title: Optional[str], note: str = "", images: Optional[list] = None) -> None:
        if title is None:
            self._work_item = None
        self.work_child_label.setText(title or note or "Choose a batch on the left.")
        images = images or []
        for i, (box, label) in enumerate(self.work_photo_labels):
            if i < len(images):
                doc_type, data = images[i]
                pix = QPixmap()
                pix.loadFromData(data)
                box.setTitle("Code card photo" if doc_type == "photo_verification" else "Child photo")
                label.setPixmap(pix.scaled(label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
            else:
                box.setTitle("")
                label.clear()
        for w in (self.work_done_btn, self.work_problem_btn, self.work_problem_combo, self.work_problem_note):
            w.setEnabled(title is not None)

    def on_finish_work_child(self, outcome: str) -> None:
        item = self._work_item
        if not item:
            return
        reason = None
        if outcome == "failed":
            choice, note = self.work_problem_combo.currentText(), self.work_problem_note.text().strip()
            if choice.startswith("Other") and not note:
                QMessageBox.warning(self, "Report a problem", "Say what the problem is.")
                return
            reason = f"{choice}: {note}" if note else choice
        bc_id = item["batch_child_id"]
        self._show_work_child(None, "Saving…")

        def saved(_res) -> None:
            self.work_problem_note.clear()
            self.statusBar().showMessage(f"Saved {item['child_id']}")
            self._load_next_child()

        def failed(exc: Exception) -> None:
            self._on_error(exc)
            self._load_next_child()

        self.runner.run(fn=lambda: self.client.finish_child(bc_id, outcome, failure_reason=reason),
                        on_success=saved, on_error=failed)
