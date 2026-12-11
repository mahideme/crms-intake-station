import sys

import os
from dotenv import load_dotenv

load_dotenv()
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from api_worker import BackgroundRunner
from crms_service_client import CRMSApiError, CRMSServiceClient


class LoginPreviewDemo(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("CRMS PySide6 Worker Demo")
        self.resize(420, 360)

        self.client = CRMSServiceClient(base_url="http://127.0.0.1:8000")
        self.runner = BackgroundRunner(self)

        self.user_input = QLineEdit("org_test")
        self.pass_input = QLineEdit(os.getenv("CRMS_DEFAULT_PASS", ""))
        self.pass_input.setEchoMode(QLineEdit.Password)

        self.login_btn = QPushButton("Login via QThread")
        self.status_label = QLabel("Idle")
        self.preview_label = QLabel("Preview will appear here")
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setMinimumHeight(200)

        row = QHBoxLayout()
        row.addWidget(self.user_input)
        row.addWidget(self.pass_input)
        row.addWidget(self.login_btn)

        layout = QVBoxLayout(self)
        layout.addLayout(row)
        layout.addWidget(self.status_label)
        layout.addWidget(self.preview_label)

        self.login_btn.clicked.connect(self.on_login_clicked)

    def on_login_clicked(self) -> None:
        username = self.user_input.text().strip()
        password = self.pass_input.text()
        self.login_btn.setEnabled(False)
        self.status_label.setText("Logging in...")

        self.runner.run(
            fn=lambda: self.client.login(username, password),
            on_success=self.on_login_success,
            on_error=self.on_login_error,
        )

    def on_login_success(self, session) -> None:
        self.login_btn.setEnabled(True)
        self.status_label.setText(f"Logged in as {session.username} ({session.role})")

    def on_login_error(self, exc: Exception) -> None:
        self.login_btn.setEnabled(True)
        self.status_label.setText("Login failed")
        msg = exc.detail if isinstance(exc, CRMSApiError) else str(exc)
        QMessageBox.critical(self, "CRMS Error", str(msg))

    def closeEvent(self, event) -> None:  # noqa: N802
        self.client.close()
        super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = LoginPreviewDemo()
    win.show()
    sys.exit(app.exec())