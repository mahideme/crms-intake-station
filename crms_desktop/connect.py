"""Connect to a server: choose this computer or the main CRMS computer, test it, and remember it.
Opened from the sign-in window and from Settings, so nobody has to edit .env."""

from __future__ import annotations

import os
import ssl
from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from api_worker import BackgroundRunner
from crms_desktop import first_run
from crms_desktop.messages import friendly_error
from crms_service_client import CRMSServiceClient


class ConnectDialog(QDialog):
    """After accept(), `client` is a tested client for the new server and the choice is saved."""

    def __init__(self, current_url: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.client: Optional[CRMSServiceClient] = None
        self.runner = BackgroundRunner(self)
        self.setWindowTitle("Connect to a server")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Where are the CRMS records kept?"))
        self.this_pc = QRadioButton("On this computer")
        self.other_pc = QRadioButton("On the main CRMS computer in the office")
        layout.addWidget(self.this_pc)
        layout.addWidget(self.other_pc)

        self.other_box = QWidget()
        form = QFormLayout(self.other_box)
        self.address = QLineEdit()
        self.address.setPlaceholderText("Name of the main computer, e.g. MAINPC")
        self.cert = QLineEdit()
        self.cert.setPlaceholderText("crms.crt, copied from the main computer")
        browse = QPushButton("Choose…")
        browse.setAutoDefault(False)
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.cert, 1)
        row.addWidget(browse)
        form.addRow("Main computer:", self.address)
        form.addRow("Certificate file:", row)
        layout.addWidget(self.other_box)

        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        self.connect_btn = QPushButton("Test and save")
        self.connect_btn.setDefault(True)
        self.connect_btn.clicked.connect(self.on_connect)
        buttons.addWidget(cancel)
        buttons.addWidget(self.connect_btn)
        layout.addLayout(buttons)

        self.other_pc.toggled.connect(self.other_box.setEnabled)
        local = first_run.is_this_pc(current_url)
        (self.this_pc if local else self.other_pc).setChecked(True)
        self.other_box.setEnabled(not local)
        if not local:
            self.address.setText(current_url)
            self.cert.setText(os.getenv("CRMS_API_CA", ""))

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Certificate", "", "Certificate (*.crt *.pem)")
        if path:
            self.cert.setText(str(Path(path)))

    def _say(self, text: str, error: bool = True) -> None:
        self.message.setStyleSheet("color: #b00020;" if error else "color: gray;")
        self.message.setText(text)

    def on_connect(self) -> None:
        if self.this_pc.isChecked():
            url = first_run.local_api_url()
            cert = str(first_run.CERT_PATH) if first_run.serves_network() else ""
        else:
            cert = self.cert.text().strip()
            if not self.address.text().strip() or not cert:
                self._say("Fill in the name of the main computer and choose the certificate file.")
                return
            try:
                url = first_run.server_url(self.address.text())
            except ValueError as exc:
                self._say(str(exc))
                return
        self.connect_btn.setEnabled(False)
        self._say("Testing the connection…", error=False)

        def test() -> CRMSServiceClient:
            client = CRMSServiceClient(url, timeout=10, verify=cert or None)
            try:
                client.health()
            finally:
                client.close()
            saved_cert = first_run.save_connection(url, cert)  # only a server that answered is saved
            return CRMSServiceClient(url, verify=saved_cert or None)

        self.runner.run(fn=test, on_success=self._connected, on_error=self._failed)

    def _connected(self, client: CRMSServiceClient) -> None:
        self.client = client
        self.accept()

    def _failed(self, exc: Exception) -> None:
        self.connect_btn.setEnabled(True)
        if isinstance(exc, ssl.SSLError):  # raised while reading the file, before any connection
            self._say("That file is not a certificate. Choose the crms.crt file from the main computer.")
        elif isinstance(exc, FileNotFoundError):
            self._say("The certificate file was not found. Choose it again.")
        else:
            self._say(friendly_error(exc)[0])

    def reject(self) -> None:
        if self.connect_btn.isEnabled():  # not in the middle of a test
            super().reject()

    def done(self, result: int) -> None:
        for thread, _task in list(self.runner._threads):
            thread.quit()
            thread.wait(5000)
        super().done(result)
