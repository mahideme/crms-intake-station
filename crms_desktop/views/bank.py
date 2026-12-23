"""Bank Check screen (audit T3-4): masked numbers, propose a change, a second person approves or rejects.

Full numbers never reach this screen; the API keeps them encrypted.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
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

STATUSES = [("Waiting for a check", "pending_check"), ("Number needs checking", "needs_check"),
            ("Imported, not checked", "imported"), ("Change rejected", "change_rejected"), ("Verified", "verified")]


class BankView:
    def _build_bank_page(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        bar = QHBoxLayout()
        self.bank_area_edit = QLineEdit()
        self.bank_area_edit.setPlaceholderText("Area code")
        self.bank_status_combo = QComboBox()
        for text, value in STATUSES:
            self.bank_status_combo.addItem(text, value)
        load = QPushButton("Load list")
        load.clicked.connect(self.on_load_bank_queue)
        for w in (QLabel("Area"), self.bank_area_edit, self.bank_status_combo, load):
            bar.addWidget(w)
        bar.addStretch(1)
        root.addLayout(bar)

        body = QHBoxLayout()
        self.bank_list = QListWidget()
        self.bank_list.setMaximumWidth(320)
        self.bank_list.currentItemChanged.connect(lambda cur, _prev: self.on_select_bank(cur))
        body.addWidget(self.bank_list)

        right = QVBoxLayout()
        self.bank_detail_label = QLabel("Choose a child on the left.")
        self.bank_detail_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.bank_detail_label.setWordWrap(True)
        right.addWidget(self.bank_detail_label)

        propose = QGroupBox("Propose a number (new, corrected, or typed again to confirm)")
        form = QFormLayout(propose)
        self.bank_holder_edit, self.bank_number_edit, self.bank_branch_edit = QLineEdit(), QLineEdit(), QLineEdit()
        self.bank_number_edit.setEchoMode(QLineEdit.Password)
        form.addRow("Account holder", self.bank_holder_edit)
        form.addRow("Account number", self.bank_number_edit)
        form.addRow("Branch", self.bank_branch_edit)
        send = QPushButton("Send for check")
        send.clicked.connect(self.on_propose_bank)
        form.addRow(send)
        right.addWidget(propose)

        check = QGroupBox("Check a proposed change (not your own)")
        lay = QHBoxLayout(check)
        self.bank_check_number_edit = QLineEdit()
        self.bank_check_number_edit.setPlaceholderText("Full number from the bank book (to approve)")
        self.bank_check_number_edit.setEchoMode(QLineEdit.Password)
        lay.addWidget(self.bank_check_number_edit, 1)
        self.bank_note_edit = QLineEdit()
        self.bank_note_edit.setPlaceholderText("Note (required to reject)")
        lay.addWidget(self.bank_note_edit, 1)
        self.bank_approve_btn, self.bank_reject_btn = QPushButton("Approve"), QPushButton("Reject")
        self.bank_approve_btn.clicked.connect(lambda: self.on_check_bank(True))
        self.bank_reject_btn.clicked.connect(lambda: self.on_check_bank(False))
        lay.addWidget(self.bank_approve_btn)
        lay.addWidget(self.bank_reject_btn)
        right.addWidget(check)
        right.addStretch(1)
        body.addLayout(right, 1)
        root.addLayout(body, 1)
        self._bank_shown = None  # (child_id, proposed_at of the proposal on screen or None)
        self._bank_child = None  # whose details the boxes hold
        return page

    def on_load_bank_queue(self) -> None:
        area = self.bank_area_edit.text().strip().upper()
        if not area:
            QMessageBox.warning(self, "Missing area", "Enter an area code.")
            return
        status = self.bank_status_combo.currentData()
        self.runner.run(fn=lambda: self.client.bank_queue(area, status),
                        on_success=self._on_bank_queue, on_error=self._on_error)

    def _on_bank_queue(self, rows: list) -> None:
        self.bank_list.clear()
        for r in rows:
            label = f"{r['child_id']}  {r.get('number') or '-'}"
            if r.get("proposed_number"):
                label += f"  -> {r['proposed_number']}"
            if r.get("shared_by"):
                label += f"  [shared with {r['shared_by']}]"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, r["child_id"])
            self.bank_list.addItem(item)
        self.statusBar().showMessage(f"{len(rows)} accounts")

    def on_select_bank(self, item) -> None:
        self._bank_shown = None
        self.bank_detail_label.setText("Loading..." if item else "Choose a child on the left.")
        child_id = item.data(Qt.UserRole) if item else None
        if child_id != self._bank_child:  # what was typed for one child must never be sent for another
            self._bank_child = child_id
            for edit in (self.bank_holder_edit, self.bank_number_edit, self.bank_branch_edit,
                         self.bank_check_number_edit, self.bank_note_edit):
                edit.clear()
        if item is None:
            return
        self.runner.run(fn=lambda: self.client.get_bank(child_id), on_success=self._on_bank, on_error=self._on_error)

    def _on_bank(self, acc: dict) -> None:
        item = self.bank_list.currentItem()
        if not item or item.data(Qt.UserRole) != acc["child_id"]:
            return  # a slow answer for a child that is no longer selected
        self._bank_shown = (acc["child_id"], (acc.get("proposed") or {}).get("at"))
        lines = [f"{acc['child_id']}  {acc.get('beneficiary_name') or ''}  status: {acc.get('status') or 'none'}",
                 f"Current: {acc.get('number') or '-'}  holder {acc.get('holder') or '-'}  "
                 f"branch {acc.get('branch') or '-'}"]
        p = acc.get("proposed")
        if p:
            lines.append(f"Proposed: {p['number']}  holder {p.get('holder') or '-'}  branch {p.get('branch') or '-'}"
                         f"  by {p.get('by_name') or p.get('by')}")
        if acc.get("shared_with"):
            lines.append("Same account as: " + ", ".join(acc["shared_with"]) + " (fine for siblings)")
        self.bank_detail_label.setText("\n".join(lines))

    def on_propose_bank(self) -> None:
        child_id = self._bank_shown[0] if self._bank_shown else None
        holder, number = self.bank_holder_edit.text().strip(), self.bank_number_edit.text().strip()
        if not child_id or not holder or not number:
            QMessageBox.warning(self, "Missing details", "Choose a child and fill in holder and number.")
            return
        branch = self.bank_branch_edit.text().strip()
        self.bank_number_edit.clear()
        self.runner.run(fn=lambda: self.client.propose_bank(child_id, holder, number, branch),
                        on_success=self._on_bank_saved, on_error=self._on_bank_error)

    def on_check_bank(self, approve: bool) -> None:
        if not self._bank_shown:
            return
        child_id, proposed_at = self._bank_shown
        number, note = self.bank_check_number_edit.text().strip(), self.bank_note_edit.text().strip()
        if not proposed_at:
            QMessageBox.information(self, "Nothing to check", "This account has no proposed change.")
            return
        if approve and not number:
            QMessageBox.warning(self, "Number needed", "Type the full number from the bank book to approve.")
            return
        if not approve and not note:
            QMessageBox.warning(self, "Note needed", "Say why the change is rejected.")
            return
        self._bank_shown = None  # one click, one decision
        self.bank_check_number_edit.clear()
        self.runner.run(fn=lambda: self.client.check_bank(child_id, approve, proposed_at, number, note),
                        on_success=self._on_bank_saved, on_error=self._on_bank_error)

    def _on_bank_error(self, exc: Exception) -> None:
        self._on_error(exc)
        self.on_select_bank(self.bank_list.currentItem())  # show the account again, buttons work again

    def _on_bank_saved(self, acc: dict) -> None:
        self.bank_note_edit.clear()
        self.statusBar().showMessage(f"{acc['child_id']}: now {acc.get('status')}")
        self.on_load_bank_queue()
