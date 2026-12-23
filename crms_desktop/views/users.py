"""Users screen (admins only): accounts (create, reset password, (de)activate) and the areas users work in."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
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

USER_COLUMNS = ["User name", "Full name", "Role", "Area", "Active", "Must change password"]
ROLES = ["employee", "organizer", "admin"]


class RoleDialog(QDialog):
    def __init__(self, user: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Role and area of {user['full_name']}")
        form = QFormLayout(self)
        self.role = QComboBox()
        self.role.addItems(ROLES)
        self.role.setCurrentText(user["role"])
        self.area = QLineEdit(user["assigned_cluster"] or "")
        self.area.setPlaceholderText("e.g. ABY (not needed for admins)")
        form.addRow("Role", self.role)
        form.addRow("Area code", self.area)
        form.addRow(QLabel("They are signed out and see the new screens when they sign in again."))
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class UsersView:
    def _build_users_page(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        bar = QHBoxLayout()
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.on_load_users)
        self.users_reset_btn = QPushButton("Reset password…")
        self.users_reset_btn.clicked.connect(self.on_reset_user_password)
        self.users_active_btn = QPushButton("Deactivate")
        self.users_active_btn.clicked.connect(self.on_toggle_user_active)
        self.users_role_btn = QPushButton("Change role or area…")
        self.users_role_btn.clicked.connect(self.on_change_role)
        for w in (refresh, self.users_role_btn, self.users_reset_btn, self.users_active_btn):
            bar.addWidget(w)
        bar.addStretch(1)
        root.addLayout(bar)

        self.users_table = QTableWidget(0, len(USER_COLUMNS))
        self.users_table.setHorizontalHeaderLabels(USER_COLUMNS)
        self.users_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.users_table.setSelectionMode(QTableWidget.SingleSelection)
        self.users_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.users_table.itemSelectionChanged.connect(self._on_user_selected)
        root.addWidget(self.users_table, 1)
        self._users: list[dict] = []

        box = QGroupBox("New user")
        form = QFormLayout(box)
        self.new_user_name = QLineEdit()
        self.new_user_full = QLineEdit()
        self.new_user_role = QComboBox()
        self.new_user_role.addItems(ROLES)
        self.new_user_area = QLineEdit()
        self.new_user_area.setPlaceholderText("e.g. ABY (not needed for admins)")
        self.new_user_pw = QLineEdit()
        self.new_user_pw.setEchoMode(QLineEdit.Password)
        self.new_user_pw.setPlaceholderText("temporary, at least 10 characters; they change it at first sign-in")
        create = QPushButton("Create user")
        create.clicked.connect(self.on_create_user)
        form.addRow("User name", self.new_user_name)
        form.addRow("Full name", self.new_user_full)
        form.addRow("Role", self.new_user_role)
        form.addRow("Area code", self.new_user_area)
        form.addRow("Temporary password", self.new_user_pw)
        form.addRow("", create)
        root.addWidget(box)
        root.addWidget(self._build_areas_box())
        root.addWidget(QLabel("Give the temporary password to the person directly. Resetting a password signs "
                              "them out everywhere."))
        self._on_user_selected()
        return page

    def _build_areas_box(self) -> QGroupBox:
        box = QGroupBox("Areas (organizers and employees need an active area)")
        row = QHBoxLayout(box)
        self.areas_list = QListWidget()
        self.areas_list.setMaximumHeight(120)
        row.addWidget(self.areas_list, 1)
        form = QFormLayout()
        self.new_area_code = QLineEdit()
        self.new_area_code.setPlaceholderText("2-4 letters, e.g. ABY; check it, it can't be edited later")
        self.new_area_region = QLineEdit()
        add = QPushButton("Add area")
        add.clicked.connect(self.on_create_area)
        toggle = QPushButton("Turn selected on/off")
        toggle.clicked.connect(self.on_toggle_area)
        form.addRow("Code", self.new_area_code)
        form.addRow("Region", self.new_area_region)
        form.addRow(add, toggle)
        row.addLayout(form)
        return box

    def _on_areas(self, areas: list) -> None:
        self.areas_list.clear()
        for a in areas:
            item = QListWidgetItem(f"{a['area_code']}  {a['macro_region']}" + ("" if a["is_active"] else "  (off)"))
            item.setData(Qt.UserRole, (a["area_code"], a["is_active"]))
            self.areas_list.addItem(item)

    def on_create_area(self) -> None:
        code, region = self.new_area_code.text().strip().upper(), self.new_area_region.text().strip()
        if not code or not region:
            QMessageBox.warning(self, "Missing details", "Enter an area code and its region.")
            return

        def done(a: dict) -> None:
            self.new_area_code.clear()
            self.statusBar().showMessage(f"Added area {a['area_code']}")
            self.on_load_users()

        self.runner.run(fn=lambda: self.client.create_area(code, region), on_success=done, on_error=self._on_error)

    def on_toggle_area(self) -> None:
        item = self.areas_list.currentItem()
        if not item:
            return
        code, active = item.data(Qt.UserRole)
        self.runner.run(fn=lambda: self.client.set_area_active(code, not active),
                        on_success=lambda a: self.on_load_users(), on_error=self._on_error)

    def _selected_user(self):
        row = self.users_table.currentRow()
        return self._users[row] if self.users_table.selectedItems() and 0 <= row < len(self._users) else None

    def _on_user_selected(self) -> None:
        u = self._selected_user()
        self.users_reset_btn.setEnabled(u is not None)
        self.users_role_btn.setEnabled(u is not None)
        self.users_active_btn.setEnabled(u is not None)
        self.users_active_btn.setText("Activate" if u and not u["is_active"] else "Deactivate")

    def on_load_users(self) -> None:
        if self.session is None or self.session.role != "admin":
            return
        self.runner.run(fn=lambda: (self.client.list_users(), self.client.list_areas()),
                        on_success=lambda r: (self._on_users(r[0]), self._on_areas(r[1])), on_error=self._on_error)

    def _on_users(self, users: list) -> None:
        self._users = users
        self.users_table.setRowCount(len(users))
        for r, u in enumerate(users):
            values = [u["username"], u["full_name"], u["role"], u["assigned_cluster"] or "",
                      "yes" if u["is_active"] else "no", "yes" if u["must_change_password"] else ""]
            for col, v in enumerate(values):
                self.users_table.setItem(r, col, QTableWidgetItem(str(v)))
        self.users_table.resizeColumnsToContents()
        self.users_table.clearSelection()
        self._on_user_selected()
        self.statusBar().showMessage(f"{len(users)} users")

    def on_create_user(self) -> None:
        name, full = self.new_user_name.text().strip(), self.new_user_full.text().strip()
        role, area = self.new_user_role.currentText(), self.new_user_area.text().strip().upper()
        pw = self.new_user_pw.text()
        if not name or not full or not pw or (role != "admin" and not area):
            QMessageBox.warning(self, "Missing details", "Fill in user name, full name, temporary password, "
                                "and an area code for organizers and employees.")
            return

        def done(u: dict) -> None:
            for w in (self.new_user_name, self.new_user_full, self.new_user_area, self.new_user_pw):
                w.clear()
            self.statusBar().showMessage(f"Created {u['username']} ({u['role']})")
            self.on_load_users()

        self.runner.run(fn=lambda: self.client.create_user(name, full, role, area, pw),
                        on_success=done, on_error=self._on_error)

    def on_reset_user_password(self) -> None:
        u = self._selected_user()
        if not u:
            return
        pw, ok = QInputDialog.getText(self, "Reset password", f"New temporary password for {u['username']}:",
                                      QLineEdit.Password)
        if not ok or not pw:
            return
        self.runner.run(fn=lambda: self.client.reset_user_password(u["user_id"], pw),
                        on_success=lambda r: (self.statusBar().showMessage(f"Password reset for {r['username']}"),
                                              self.on_load_users()),
                        on_error=self._on_error)

    def on_change_role(self) -> None:
        u = self._selected_user()
        if not u:
            return
        dialog = RoleDialog(u, self)
        if dialog.exec() != QDialog.Accepted:
            return
        role, area = dialog.role.currentText(), dialog.area.text().strip().upper()
        self.runner.run(fn=lambda: self.client.change_role(u["user_id"], role, area),
                        on_success=lambda r: (self.statusBar().showMessage(f"{r['username']} is now {r['role']}"),
                                              self.on_load_users()),
                        on_error=self._on_error)

    def on_toggle_user_active(self) -> None:
        u = self._selected_user()
        if not u:
            return
        make_active = not u["is_active"]
        verb = "Activate" if make_active else "Deactivate"
        if QMessageBox.question(self, verb, f"{verb} {u['username']}?") != QMessageBox.Yes:
            return
        self.runner.run(fn=lambda: self.client.set_user_active(u["user_id"], make_active),
                        on_success=lambda r: (self.statusBar().showMessage(f"{verb}d {r['username']}"),
                                              self.on_load_users()),
                        on_error=self._on_error)
