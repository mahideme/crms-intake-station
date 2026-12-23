"""Sign-in, password change, health check and Settings screen."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from crms_desktop.connect import ConnectDialog
from crms_desktop.first_run import is_this_pc
from crms_desktop.sign_in import SignInDialog
from crms_service_client import CRMSServiceClient, SessionInfo

ROLE_NAMES = {"admin": "Admin", "organizer": "Organizer", "employee": "Employee"}


class SessionView:
    """Mixed into CRMSIntakeStationWindow; uses its widgets and client."""

    def _build_settings_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form_box = QGroupBox("Settings")
        form = QFormLayout(form_box)

        self.server_address_label = QLabel(self.client.base_url)
        self._prefs = QSettings("CRMS", "Desktop")
        # "Try CRMS" keeps its drafts and pictures in its own folder (scripts/try_crms.py).
        try_data = os.getenv("CRMS_TRY_DATA", "")
        self.storage_root_edit = QLineEdit(try_data or str(self._prefs.value("data_folder", r"C:\CRMS_Data")))
        self.storage_root_edit.setReadOnly(bool(try_data))
        self.default_area_edit = QLineEdit(str(self._prefs.value("default_area", "")))
        self.default_area_edit.setPlaceholderText("Area code, e.g. ABY")
        self.change_server_btn = QPushButton("Change server…")

        form.addRow("Server:", self.server_address_label)
        form.addRow("", self.change_server_btn)
        self.change_server_btn.setEnabled(not try_data)
        form.addRow("Data folder:", self.storage_root_edit)
        form.addRow("Default area code:", self.default_area_edit)

        layout.addWidget(form_box)
        layout.addWidget(self._build_backup_box())
        layout.addStretch(1)

        self.change_server_btn.clicked.connect(self.on_change_server)
        self.storage_root_edit.editingFinished.connect(
            lambda: try_data or self._prefs.setValue("data_folder", self.storage_root_edit.text().strip()))
        self.default_area_edit.editingFinished.connect(
            lambda: self._prefs.setValue("default_area", self.default_area_edit.text().strip().upper()))
        return page

    def _build_backup_box(self) -> QGroupBox:
        self.backup_box = QGroupBox("Backups (on the main computer)")
        form = QFormLayout(self.backup_box)
        row = QHBoxLayout()
        self.backup_folder_edit = QLineEdit()
        self.backup_folder_edit.setPlaceholderText("e.g. E:\\CRMS_Backups, on an external drive or a second disk")
        self.backup_browse_btn = QPushButton("Choose…")
        self.backup_browse_btn.clicked.connect(self.on_browse_backup_folder)
        self.backup_save_btn = QPushButton("Save folder")
        self.backup_save_btn.clicked.connect(self.on_save_backup_folder)
        for w in (self.backup_folder_edit, self.backup_browse_btn, self.backup_save_btn):
            row.addWidget(w)
        self.backup_status_label = QLabel()
        self.backup_status_label.setWordWrap(True)
        self.backup_run_btn = QPushButton("Back up now")
        self.backup_run_btn.clicked.connect(lambda: self._backup_call(lambda: self.client.run_backup()))
        form.addRow("Backup folder:", row)
        form.addRow("Last backup:", self.backup_status_label)
        form.addRow("", self.backup_run_btn)
        self.backup_box.setVisible(False)
        self._backup_timer = QTimer(self)  # while a backup runs, look every 3 seconds whether it has finished
        self._backup_timer.setSingleShot(True)
        self._backup_timer.setInterval(3000)
        self._backup_timer.timeout.connect(self.on_load_backup)
        return self.backup_box

    def on_save_backup_folder(self) -> None:
        folder = self.backup_folder_edit.text().strip()
        self._backup_call(lambda: self.client.set_backup_folder(folder))

    def on_browse_backup_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Backup folder")
        if folder:
            self.backup_folder_edit.setText(str(Path(folder)))
            self.backup_folder_edit.setModified(True)  # chosen, not saved yet

    def on_load_backup(self) -> None:
        if self.session is not None and self.session.role == "admin":
            self._backup_call(lambda: self.client.backup_status())

    def _backup_call(self, fn) -> None:
        self.runner.run(fn=fn, on_success=self._on_backup, on_error=self._on_error)

    def _on_backup(self, data: dict[str, Any]) -> None:
        if self.session is None:
            return
        from crms_desktop.views.dashboard import backup_text

        available, running = data["available"], data["running"]
        if not self.backup_folder_edit.isModified() or self.backup_folder_edit.text().strip() == data["folder"]:
            self.backup_folder_edit.setText(data["folder"])  # but never over what the admin is typing
        for w in (self.backup_folder_edit, self.backup_save_btn, self.backup_browse_btn):
            w.setEnabled(available)
        self.backup_browse_btn.setVisible(is_this_pc(self.client.base_url))  # other PCs can't see its disks
        self.backup_run_btn.setEnabled(available and bool(data["folder"]) and not running)
        self.backup_run_btn.setText("Backing up…" if running else "Back up now")
        text = backup_text(data["last"])[0] if available else (
            "Backups work in the installed CRMS, not in Try CRMS. If this is the installed one, run Install CRMS "
            "on the main computer once.")
        self.backup_status_label.setText("A backup is running. You can keep working." if running else text)
        if running:
            self._backup_timer.start()

    def ask_sign_in(self, notice: str = "") -> bool:
        """Show the sign-in window; True once signed in (the main window is then shown)."""
        dialog = SignInDialog(self.client, notice)
        self._sign_in_dialog = dialog  # kept until the next sign-in so its finished thread can clean up first
        accepted = dialog.exec() == QDialog.Accepted
        if dialog.client is not self.client:  # changed on the sign-in window
            self._use_client(dialog.client)
        if not accepted or dialog.session is None:
            return False
        self._on_login_ok(dialog.session)
        self.show()
        self.raise_()
        return True

    def _on_login_ok(self, info: SessionInfo) -> None:
        self.session = info
        self.logout_btn.setEnabled(True)
        self._set_workspace_enabled(True)
        self._show_sections_for_role(info.role)
        if self.employee_reports_blocked(info.role):
            for btn in (self.refresh_dashboard_btn, self.export_report_btn, self.export_pdf_btn):
                btn.setEnabled(False)
                btn.setToolTip("Organizers and admins only")
        default_area = info.assigned_cluster or self.default_area_edit.text().strip().upper()
        for edit in (self.import_area_edit, self.verify_area_edit, self.bank_area_edit, self.dup_area_edit,
                     self.batches_area_edit):
            if default_area and not edit.text().strip():
                edit.setText(default_area)
        area = f" · Area {info.assigned_cluster}" if info.assigned_cluster else ""
        self.session_label.setText(f"Signed in as {info.full_name} · {ROLE_NAMES.get(info.role, info.role)}{area}")
        self.activity_log.append(f"Signed in as {info.username} ({info.role}{area}).")
        self._verify_set_role(info.role)
        self.backup_box.setVisible(info.role == "admin")
        self.on_check_health()
        self.switch_section(self.HOME_SECTION.get(info.role, "Dashboard"))

    @staticmethod
    def employee_reports_blocked(role: str) -> bool:
        return role == "employee"

    def on_logout(self) -> None:
        self.logout_btn.setEnabled(False)
        self.runner.run(
            fn=self.client.logout,
            on_success=lambda _: self._after_sign_out(""),
            on_error=lambda _exc: self._after_sign_out(""),  # signed out here either way
        )

    def _session_ended(self, notice: str) -> None:
        """The server ended the session (idle timeout, account off): back to the sign-in window."""
        self.client._token = None
        self._after_sign_out(notice)

    def _after_sign_out(self, notice: str) -> None:
        self._on_logout_ok()
        self.hide()
        if not self.ask_sign_in(notice):
            self.close()

    def _on_logout_ok(self) -> None:
        self.session = None
        self.logout_btn.setEnabled(False)
        self._set_workspace_enabled(False)
        self._show_sections_for_role(None)
        for btn in (self.refresh_dashboard_btn, self.export_report_btn, self.export_pdf_btn):
            btn.setEnabled(True)
            btn.setToolTip("")
        if not self.pages["Dashboard"].isVisible():
            self.switch_section("Dashboard")
        self.users_table.setRowCount(0)
        self._users = []
        self.areas_list.clear()
        self.bank_list.clear()
        self._reset_import()
        self._backup_timer.stop()
        self.backup_box.setVisible(False)
        self.backup_folder_edit.clear()
        self.session_label.setText("Not signed in")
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
        ok = data.get("status", "ok") == "ok"
        self.kpi_backend_label.setText("Server: working" if ok else "Server: has a problem")
        from crms_desktop.views.dashboard import backup_text

        text, warn = backup_text(data.get("backup"))
        self.kpi_backup_label.setText(text)
        self.kpi_backup_label.setStyleSheet("color: #b00020; font-weight: bold;" if warn else "color: #1b5e20;")
        self.statusBar().showMessage("Connected to the CRMS server" if ok else "The CRMS server has a problem")

    def on_change_server(self) -> None:
        dialog = ConnectDialog(self.client.base_url, self)
        self._connect_dialog = dialog  # kept so its finished thread can clean up
        if dialog.exec() != QDialog.Accepted or dialog.client is None:
            return
        try:
            self.client.logout()
        except Exception:  # noqa: BLE001 - the old server may be gone; we sign in again anyway
            pass
        self.client.close()
        self._use_client(dialog.client)
        self._after_sign_out("Connected. Sign in with your user name and password.")

    def _use_client(self, client: CRMSServiceClient) -> None:
        self.client = client
        self.server_address_label.setText(client.base_url)
