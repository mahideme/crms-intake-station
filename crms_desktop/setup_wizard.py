"""First-time setup wizard: replaces editing .env and running the setup scripts by hand."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

from api_worker import BackgroundRunner
from crms_desktop import first_run
from crms_desktop.messages import friendly_error
from crms_desktop.sign_in import MIN_PASSWORD_LENGTH

INTRO, DATABASE, ADMIN, BANK_KEY, RUN, OTHER_PC = range(6)


def _wrap(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    return label


def _error() -> QLabel:
    label = _wrap("")
    label.setStyleSheet("color: #b00020;")
    return label


class IntroPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("Welcome to CRMS")
        self.setSubTitle("This runs once, to get this computer ready.")
        layout = QVBoxLayout(self)
        self.main_pc = QRadioButton("This is the main CRMS computer. The records and photos are kept here.")
        self.other_pc = QRadioButton("This is another office computer. It uses the main CRMS computer.")
        self.main_pc.setChecked(True)
        layout.addWidget(self.main_pc)
        layout.addWidget(self.other_pc)
        layout.addWidget(_wrap("Set up the main computer first. PostgreSQL must already be installed on it."))

    def nextId(self) -> int:  # noqa: N802
        return DATABASE if self.main_pc.isChecked() else OTHER_PC


class DatabasePage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("Database and data folder")
        self.setSubTitle("CRMS keeps its records in PostgreSQL on this computer.")
        form = QFormLayout(self)
        self.pg_password = QLineEdit()
        self.pg_password.setEchoMode(QLineEdit.Password)
        self.data_folder = QLineEdit(r"C:\CRMS_Data")
        browse = QPushButton("Choose…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.data_folder, 1)
        row.addWidget(browse)
        form.addRow(_wrap("Type the password of the PostgreSQL user “postgres” (chosen when PostgreSQL was "
                          "installed). It is used only now and is not saved."))
        form.addRow("PostgreSQL password:", self.pg_password)
        form.addRow(_wrap("Photos and documents are kept in this folder. Pick a disk with plenty of space."))
        form.addRow("Data folder:", row)
        self.backup_folder = QLineEdit()
        self.backup_folder.setPlaceholderText(r"for example E:\CRMS_Backups on an external drive")
        backup_browse = QPushButton("Choose…")
        backup_browse.clicked.connect(self._browse_backup)
        backup_row = QHBoxLayout()
        backup_row.addWidget(self.backup_folder, 1)
        backup_row.addWidget(backup_browse)
        form.addRow(_wrap("Every night CRMS copies the records and photos to this folder. Use an external drive "
                          "or a second disk, never the same disk as the data folder."))
        form.addRow("Backup folder:", backup_row)
        self.error = _error()
        form.addRow(self.error)

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Data folder", self.data_folder.text())
        if folder:
            self.data_folder.setText(str(Path(folder)))

    def _browse_backup(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Backup folder", self.backup_folder.text())
        if folder:
            self.backup_folder.setText(str(Path(folder)))

    def validatePage(self) -> bool:  # noqa: N802
        if not self.pg_password.text() or not self.data_folder.text().strip():
            self.error.setText("Fill in the password and the data folder.")
            return False
        backup = self.backup_folder.text().strip()
        if backup and Path(backup).drive and Path(backup).drive == Path(self.data_folder.text().strip()).drive:
            self.error.setText("The backup folder is on the same disk as the data folder. Choose another disk, "
                               "or leave the box empty to set backups up later.")
            return False
        self.error.setText("Checking PostgreSQL…")
        self.repaint()
        problem = first_run.check_postgres(self.wizard().host_settings())
        self.error.setText(problem or "")
        return problem is None


class AdminPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("Your admin account")
        self.setSubTitle("The admin adds everyone else later, on the Users screen.")
        form = QFormLayout(self)
        self.username = QLineEdit()
        self.full_name = QLineEdit()
        self.password = QLineEdit()
        self.again = QLineEdit()
        for edit in (self.password, self.again):
            edit.setEchoMode(QLineEdit.Password)
        form.addRow("User name:", self.username)
        form.addRow("Full name:", self.full_name)
        form.addRow("Password:", self.password)
        form.addRow("Type it again:", self.again)
        form.addRow(_wrap(f"At least {MIN_PASSWORD_LENGTH} characters, and not the user name."))
        self.error = _error()
        form.addRow(self.error)

    def validatePage(self) -> bool:  # noqa: N802
        user, pw = self.username.text().strip(), self.password.text()
        problem = None
        if not user or not self.full_name.text().strip():
            problem = "Fill in the user name and full name."
        elif len(pw) < MIN_PASSWORD_LENGTH:
            problem = f"The password needs at least {MIN_PASSWORD_LENGTH} characters."
        elif pw != self.again.text():
            problem = "The two passwords are not the same."
        elif pw.strip().lower() == user.lower():
            problem = "The password can't be the user name."
        self.error.setText(problem or "")
        return problem is None


class BankKeyPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        from crms.bank_crypto import new_key

        self.key = new_key()
        self.setTitle("Bank key")
        self.setSubTitle("Bank account numbers are locked with this key.")
        layout = QVBoxLayout(self)
        layout.addWidget(_wrap("Without this key nobody can read the account numbers again, not even with a "
                               "backup. Save a copy on a USB stick and keep it in a locked drawer, away from "
                               "this computer and its backups."))
        self.key_edit = QLineEdit(self.key)
        self.key_edit.setReadOnly(True)
        layout.addWidget(self.key_edit)
        save = QPushButton("Save the key to a file…")
        save.clicked.connect(self._save)
        layout.addWidget(save)
        self.saved_label = _wrap("")
        layout.addWidget(self.saved_label)
        self.confirm = QCheckBox("I saved a copy of the key away from this computer.")
        layout.addWidget(self.confirm)
        self.registerField("bankKeySaved*", self.confirm)

    def _save(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save bank key", "CRMS bank key.txt", "Text (*.txt)")
        if path:
            Path(path).write_text("CRMS bank key (CRMS_BANK_KEY). Keep it secret.\n" + self.key + "\n",
                                  encoding="utf-8")
            self.saved_label.setText(f"Saved to {path}")


class _Progress(QObject):
    line = Signal(str)


class RunPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("Setting up")
        self.setSubTitle("This takes about a minute.")
        layout = QVBoxLayout(self)
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        layout.addWidget(self.log)
        self.error = _error()
        layout.addWidget(self.error)
        self.retry = QPushButton("Try again")
        self.retry.clicked.connect(self._start)
        self.retry.hide()
        layout.addWidget(self.retry)
        self.done_ok = False
        self.runner = BackgroundRunner(self)
        self.progress = _Progress()
        self.progress.line.connect(self.log.append)

    def initializePage(self) -> None:  # noqa: N802
        self._start()

    def _start(self) -> None:
        self.retry.hide()
        self.error.clear()
        settings = self.wizard().host_settings()
        emit = self.progress.line.emit

        def work() -> None:
            first_run.set_up_main_pc(settings, emit)
            first_run.ensure_server(emit)

        self.runner.run(fn=work, on_success=self._finished, on_error=self._failed)

    def _finished(self, _result) -> None:
        self.done_ok = True
        self.log.append("All set. Click Finish, then sign in with your admin account.")
        self.completeChanged.emit()

    def _failed(self, exc: Exception) -> None:
        self.error.setText("Setup stopped: " + friendly_error(exc)[0] + f"\n({exc})")
        self.retry.show()

    def isComplete(self) -> bool:  # noqa: N802
        return self.done_ok

    def nextId(self) -> int:  # noqa: N802
        return -1


class OtherPcPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("Connect to the main CRMS computer")
        self.setSubTitle("Ask your admin for the computer's name and the certificate file (crms.crt).")
        form = QFormLayout(self)
        self.address = QLineEdit()
        self.address.setPlaceholderText("Name of the main computer, e.g. MAINPC")
        self.cert = QLineEdit()
        browse = QPushButton("Choose…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.cert, 1)
        row.addWidget(browse)
        form.addRow("Main computer:", self.address)
        form.addRow("Certificate file:", row)
        self.error = _error()
        form.addRow(self.error)

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Certificate", "", "Certificate (*.crt *.pem)")
        if path:
            self.cert.setText(path)

    def validatePage(self) -> bool:  # noqa: N802
        from crms_service_client import CRMSServiceClient

        url, cert = self.address.text().strip(), self.cert.text().strip()
        if not url or not cert:
            self.error.setText("Fill in both boxes.")
            return False
        try:
            url = first_run.server_url(url)
        except ValueError as exc:
            self.error.setText(str(exc))
            return False
        self.error.setText("Testing the connection…")
        self.repaint()
        try:
            client = CRMSServiceClient(url, timeout=10, verify=cert)
            try:
                client.health()
            finally:
                client.close()
        except Exception as exc:  # noqa: BLE001 - shown to the user in plain words
            self.error.setText(friendly_error(exc)[0])
            return False
        first_run.write_env(first_run.client_env_text(url, first_run.install_certificate(cert)))
        return True

    def nextId(self) -> int:  # noqa: N802
        return -1


class SetupWizard(QWizard):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("CRMS setup")
        self.setMinimumSize(560, 440)
        self.setOption(QWizard.NoBackButtonOnLastPage, True)
        self.intro, self.database, self.admin = IntroPage(), DatabasePage(), AdminPage()
        self.bank_key, self.run_page, self.other_pc = BankKeyPage(), RunPage(), OtherPcPage()
        for page_id, page in ((INTRO, self.intro), (DATABASE, self.database), (ADMIN, self.admin),
                              (BANK_KEY, self.bank_key), (RUN, self.run_page), (OTHER_PC, self.other_pc)):
            self.setPage(page_id, page)
        self.setStartId(INTRO)

    def host_settings(self) -> first_run.HostSettings:
        """From the pages. A retry gets a new app password, which is fine: each run sets it again."""
        return first_run.HostSettings(
            pg_password=self.database.pg_password.text(),
            data_folder=self.database.data_folder.text().strip(),
            admin_username=self.admin.username.text().strip(),
            admin_full_name=self.admin.full_name.text().strip(),
            admin_password=self.admin.password.text(),
            bank_key=self.bank_key.key,
            backup_folder=self.database.backup_folder.text().strip(),
        )

    def reject(self) -> None:
        if self.currentId() == RUN and not self.run_page.done_ok and self.run_page.runner._threads:
            return  # don't close halfway through creating the database
        super().reject()

    def done(self, result: int) -> None:
        for thread, _task in list(self.run_page.runner._threads):
            thread.wait(60000)
        super().done(result)
