"""Sign-in window shown before the main window, with the first-time password change on a second page."""

from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from api_worker import BackgroundRunner
from crms_desktop.connect import ConnectDialog
from crms_desktop.messages import friendly_error
from crms_service_client import CRMSServiceClient, SessionInfo

TRY_USERS = (("Organizer", "org1"), ("Employee", "emp1"), ("Admin", "admin"))  # scripts/make_test_data.py
MIN_PASSWORD_LENGTH = 10  # same rule as the server (crms/config.py)


def _error_label() -> QLabel:
    label = QLabel()
    label.setWordWrap(True)
    label.setStyleSheet("color: #b00020;")
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


class SignInDialog(QDialog):
    def __init__(self, client: CRMSServiceClient, notice: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.client = client
        self.session: Optional[SessionInfo] = None
        self.runner = BackgroundRunner(self)
        self.settings = QSettings("CRMS", "Desktop")
        self.try_password = os.getenv("CRMS_TRY_PASSWORD", "")  # only set by "Try CRMS" (scripts/try_crms.py)
        self.setWindowTitle("CRMS — Sign in")
        self.setMinimumWidth(420)
        self.setStyleSheet("QLineEdit, QPushButton { font-size: 14px; padding: 6px; }")

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_sign_in_page(notice))
        self.pages.addWidget(self._build_new_password_page())
        layout = QVBoxLayout(self)
        layout.addWidget(self.pages)
        self.server_label = QLabel(f"Server: {client.base_url}")
        self.server_label.setStyleSheet("color: gray; font-size: 11px;")
        self.connect_btn = QPushButton("Connect to a server…")
        self.connect_btn.setStyleSheet("font-size: 11px; padding: 3px 8px;")
        self.connect_btn.setAutoDefault(False)
        self.connect_btn.clicked.connect(self.on_connect_to_server)
        self.connect_btn.setVisible(not self.try_password)  # "Try CRMS" always uses its own server
        server_row = QHBoxLayout()
        server_row.addWidget(self.server_label, 1)
        server_row.addWidget(self.connect_btn)
        layout.addLayout(server_row)

    # --- page 1: user name and password ---

    def _build_sign_in_page(self, notice: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = QLabel("CRMS Child Records")
        heading.setStyleSheet("font-size: 20px; font-weight: bold;")
        layout.addWidget(heading)
        layout.addWidget(QLabel("Sign in to start work."))

        self.notice_label = QLabel(notice)
        self.notice_label.setWordWrap(True)
        self.notice_label.setStyleSheet("color: #8a5a00;")
        self.notice_label.setVisible(bool(notice))
        layout.addWidget(self.notice_label)

        form = QFormLayout()
        self.user_edit = QLineEdit("" if self.try_password else str(self.settings.value("last_user", "")))
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.Password)
        form.addRow("User name:", self.user_edit)
        form.addRow("Password:", self.pass_edit)
        layout.addLayout(form)

        self.sign_in_error = _error_label()
        layout.addWidget(self.sign_in_error)

        self.sign_in_btn = QPushButton("Sign in")
        self.sign_in_btn.setDefault(True)
        self.sign_in_btn.clicked.connect(self.on_sign_in)
        layout.addWidget(self.sign_in_btn)
        if self.try_password:
            layout.addWidget(self._build_try_row())
        else:
            hint = QLabel("Forgot your password? Ask your admin to reset it.")
            hint.setStyleSheet("color: gray;")
            layout.addWidget(hint)
        (self.pass_edit if self.user_edit.text() else self.user_edit).setFocus()
        return page

    def on_connect_to_server(self) -> None:
        if not self.sign_in_btn.isEnabled() or self.pages.currentIndex() != 0:
            return  # signing in, or choosing a new password, on the current server
        dialog = ConnectDialog(self.client.base_url, self)
        self._connect_dialog = dialog  # kept so its finished thread can clean up
        if dialog.exec() != QDialog.Accepted or dialog.client is None:
            return
        self.client.close()
        self.client = dialog.client  # the main window takes it over (SessionView.ask_sign_in)
        self.server_label.setText(f"Server: {self.client.base_url}")
        self.sign_in_error.clear()
        self.notice_label.setText("Connected. Sign in with your user name and password.")
        self.notice_label.show()

    def _build_try_row(self) -> QWidget:
        """One click signs in as a sample user; the children are made up."""
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.addWidget(QLabel("Trying CRMS with made-up children? Sign in as:"))
        row = QHBoxLayout()
        self.try_buttons = {}
        for label, username in TRY_USERS:
            btn = QPushButton(label)
            btn.setAutoDefault(False)
            btn.clicked.connect(lambda _checked=False, name=username: self._sign_in_as(name))
            self.try_buttons[username] = btn
            row.addWidget(btn)
        layout.addLayout(row)
        return box

    def _sign_in_as(self, username: str) -> None:
        if not self.sign_in_btn.isEnabled():
            return  # already signing in
        self.user_edit.setText(username)
        self.pass_edit.setText(self.try_password)
        self.on_sign_in()

    def on_sign_in(self) -> None:
        username, password = self.user_edit.text().strip(), self.pass_edit.text()
        if not username or not password:
            self.sign_in_error.setText("Type your user name and password.")
            return
        self.sign_in_error.setText("Signing in…")
        self.sign_in_btn.setEnabled(False)
        self.runner.run(fn=lambda: self.client.login(username, password),
                        on_success=self._on_signed_in, on_error=self._on_sign_in_failed)

    def _on_signed_in(self, info: SessionInfo) -> None:
        self.sign_in_btn.setEnabled(True)
        self.sign_in_error.clear()
        if not self.try_password:
            self.settings.setValue("last_user", info.username)
        self.session = info
        if info.must_change_password:
            self.pages.setCurrentIndex(1)
            self.new_pass_edit.setFocus()
            return
        self.accept()

    def _on_sign_in_failed(self, exc: Exception) -> None:
        self.sign_in_btn.setEnabled(True)
        text, details = friendly_error(exc)
        self.sign_in_error.setText(text)
        self.sign_in_error.setToolTip(details)
        self.layout().activate()
        self.resize(self.width(), max(self.height(), self.layout().totalHeightForWidth(self.width())))
        self.pass_edit.selectAll()
        self.pass_edit.setFocus()

    # --- page 2: choose a new password ---

    def _build_new_password_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = QLabel("Choose your own password")
        heading.setStyleSheet("font-size: 18px; font-weight: bold;")
        layout.addWidget(heading)
        intro = QLabel("You signed in with a temporary password. Choose a new one that only you know: "
                       f"at least {MIN_PASSWORD_LENGTH} characters, and not your user name.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        self.new_pass_edit = QLineEdit()
        self.again_pass_edit = QLineEdit()
        for edit in (self.new_pass_edit, self.again_pass_edit):
            edit.setEchoMode(QLineEdit.Password)
        form.addRow("New password:", self.new_pass_edit)
        form.addRow("Type it again:", self.again_pass_edit)
        layout.addLayout(form)

        self.new_pass_error = _error_label()
        layout.addWidget(self.new_pass_error)
        self.save_pass_btn = QPushButton("Save and continue")
        self.save_pass_btn.clicked.connect(self.on_save_password)
        layout.addWidget(self.save_pass_btn)
        back = QPushButton("Cancel")
        back.clicked.connect(self._back_to_sign_in)
        layout.addWidget(back)
        layout.addStretch(1)
        return page

    def on_save_password(self) -> None:
        new, again = self.new_pass_edit.text(), self.again_pass_edit.text()
        if len(new) < MIN_PASSWORD_LENGTH:
            self.new_pass_error.setText(f"The password needs at least {MIN_PASSWORD_LENGTH} characters.")
            return
        if new != again:
            self.new_pass_error.setText("The two passwords are not the same. Type them again.")
            return
        if self.session and new.strip().lower() == self.session.username.strip().lower():
            self.new_pass_error.setText("The password can't be your user name.")
            return
        current = self.pass_edit.text()
        self.save_pass_btn.setEnabled(False)
        self.new_pass_error.setText("Saving…")
        self.runner.run(fn=lambda: self.client.change_password(current, new),
                        on_success=self._on_password_saved, on_error=self._on_password_failed)

    def _on_password_saved(self, _result) -> None:
        self.save_pass_btn.setEnabled(True)
        self.session.must_change_password = False
        self.pass_edit.clear()
        self.accept()

    def _on_password_failed(self, exc: Exception) -> None:
        self.save_pass_btn.setEnabled(True)
        text, details = friendly_error(exc)
        self.new_pass_error.setText(text)
        self.new_pass_error.setToolTip(details)

    def _back_to_sign_in(self) -> None:
        try:
            self.client.logout()
        except Exception:  # noqa: BLE001 - already signed out on the server is fine
            pass
        self.session = None
        for edit in (self.pass_edit, self.new_pass_edit, self.again_pass_edit):
            edit.clear()
        self.new_pass_error.clear()
        self.pages.setCurrentIndex(0)
        self.pass_edit.setFocus()

    def done(self, result: int) -> None:
        # The window is thrown away after it closes; a sign-in thread still finishing would crash Qt.
        for thread, _task in list(self.runner._threads):
            thread.quit()
            thread.wait(5000)
        super().done(result)

    def reject(self) -> None:
        if self.session is not None:  # closed on the password page: don't leave a half-open session
            self._back_to_sign_in()
        super().reject()
