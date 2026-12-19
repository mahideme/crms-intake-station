"""Sign-in, password change, health check and Settings screen."""

from __future__ import annotations

import os
from typing import Any

from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from crms_service_client import CRMSServiceClient, SessionInfo


class SessionView:
    """Mixed into CRMSIntakeStationWindow; uses its widgets and client."""

    def _build_settings_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form_box = QGroupBox("Paths & Connection Settings")
        form = QFormLayout(form_box)

        self.api_url_edit = QLineEdit(os.getenv("CRMS_API_URL", "http://127.0.0.1:8000"))
        self.storage_root_edit = QLineEdit(r"C:\CRMS_Data")
        self.default_area_edit = QLineEdit()
        self.default_area_edit.setPlaceholderText("Area code, e.g. ABY")
        self.apply_settings_btn = QPushButton("Apply Connection URL")

        form.addRow("FastAPI Base URL:", self.api_url_edit)
        form.addRow("Local Data Root:", self.storage_root_edit)
        form.addRow("Default Area Code:", self.default_area_edit)
        form.addRow("", self.apply_settings_btn)

        layout.addWidget(form_box)
        layout.addStretch(1)

        self.apply_settings_btn.clicked.connect(self.on_apply_settings)
        return page

    def on_login(self) -> None:
        username = self.username_edit.text().strip()
        password = self.password_edit.text()
        if not username or not password:
            QMessageBox.warning(self, "Missing Input", "Enter username and password.")
            return

        self.login_btn.setEnabled(False)
        self.statusBar().showMessage("Signing in...")
        self.runner.run(
            fn=lambda: self.client.login(username, password),
            on_success=self._on_login_ok,
            on_error=self._on_error,
        )

    def _on_login_ok(self, info: SessionInfo) -> None:
        if info.must_change_password:
            self._force_password_change(info)
            return
        self.session = info
        self.login_btn.setEnabled(True)
        self.logout_btn.setEnabled(True)
        self._set_workspace_enabled(True)
        self.nav_buttons["Users"].setVisible(info.role == "admin")
        cluster = info.assigned_cluster or "none"
        self.session_label.setText(f"{info.full_name} ({info.role}) | Cluster: {cluster}")
        self.activity_log.append(f"Signed in as {info.username} (role={info.role}, cluster={cluster}).")
        self.on_check_health()

    def _force_password_change(self, info: SessionInfo) -> None:
        """The account has a temporary password: set a new one before working."""
        self.login_btn.setEnabled(True)
        current = self.password_edit.text()
        new_pw, ok = QInputDialog.getText(
            self,
            "Change Password",
            "Your password must be changed before you continue.\nNew password (at least 10 characters):",
            QLineEdit.Password,
        )
        again = ""
        if ok and new_pw:
            again, ok = QInputDialog.getText(
                self, "Change Password", "Type the new password again:", QLineEdit.Password
            )
        if not ok or not new_pw:
            self.statusBar().showMessage("Password not changed; signing out")
            self.on_logout()
            return
        if new_pw != again:
            QMessageBox.warning(self, "Change Password", "The two passwords don't match. Sign in and try again.")
            self.on_logout()
            return

        def done(_: Any) -> None:
            self.password_edit.clear()
            info.must_change_password = False
            self.activity_log.append("Password changed.")
            self._on_login_ok(info)

        def failed(exc: Exception) -> None:
            self._on_error(exc)
            self.on_logout()

        self.runner.run(fn=lambda: self.client.change_password(current, new_pw), on_success=done, on_error=failed)

    def on_logout(self) -> None:
        self.runner.run(
            fn=self.client.logout,
            on_success=lambda _: self._on_logout_ok(),
            on_error=self._on_error,
        )

    def _on_logout_ok(self) -> None:
        self.session = None
        self.login_btn.setEnabled(True)
        self.logout_btn.setEnabled(False)
        self._set_workspace_enabled(False)
        self.nav_buttons["Users"].setVisible(False)
        if self.pages["Users"].isVisible():
            self.switch_section("Dashboard")
        self.users_table.setRowCount(0)
        self._users = []
        self.areas_list.clear()
        self.session_label.setText("Signed out")
        self.statusBar().showMessage("Signed out")

    def on_check_health(self) -> None:
        self.refresh_health_btn.setEnabled(False)
        self.runner.run(
            fn=self.client.health,
            on_success=self._on_health_ok,
            on_error=self._on_error,
        )

    def _on_health_ok(self, data: dict[str, Any]) -> None:
        self.refresh_health_btn.setEnabled(True)
        status = data.get("status", "ok")
        self.kpi_backend_label.setText(f"Backend: {status.upper()}")
        self.statusBar().showMessage(f"Backend health: {status}")

    def on_apply_settings(self) -> None:
        new_url = self.api_url_edit.text().strip()
        if not new_url:
            QMessageBox.warning(self, "Invalid URL", "FastAPI Base URL cannot be empty.")
            return
        try:
            new_client = CRMSServiceClient(base_url=new_url, verify=os.getenv("CRMS_API_CA"))
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid URL", str(exc))
            return
        was_logged_in = self.session is not None
        self.client.close()
        self.client = new_client
        self.session = None
        self.logout_btn.setEnabled(False)
        if was_logged_in:
            self._set_workspace_enabled(False)
            self.session_label.setText("Signed out (URL changed — please sign in again)")
        self.statusBar().showMessage(f"Updated API URL to {new_url}")

