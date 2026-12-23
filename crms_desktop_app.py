"""Start the CRMS desktop app: setup the first time, then the sign-in window, then the main window."""

import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from PySide6.QtWidgets import QApplication, QMessageBox

from crms_desktop.first_run import ENV_PATH, needs_setup

load_dotenv(ENV_PATH)

from crms_desktop.window import CRMSIntakeStationWindow  # noqa: E402

CRASH_LOG = Path(__file__).resolve().parent / "logs" / "desktop-errors.log"


def report_crash(kind, value, tb) -> None:
    """The icon starts pythonw.exe, which has no window for errors: keep them in a file and tell the user."""
    try:
        CRASH_LOG.parent.mkdir(exist_ok=True)
        with CRASH_LOG.open("a", encoding="utf-8") as f:
            f.write(f"--- {datetime.now():%Y-%m-%d %H:%M:%S}\n{''.join(traceback.format_exception(kind, value, tb))}")
        QMessageBox.critical(None, "CRMS", "Something went wrong in CRMS. Your admin can find the details in\n"
                             f"{CRASH_LOG}")
    except Exception:  # noqa: BLE001 - never fail while reporting a failure
        pass


if __name__ == "__main__":
    sys.excepthook = report_crash
    app = QApplication(sys.argv)
    if needs_setup() or "--setup" in sys.argv:
        from crms_desktop.setup_wizard import SetupWizard

        if ENV_PATH.exists():
            QMessageBox.information(None, "CRMS setup", "This computer is already set up. To start over, "
                                    "your admin must first move the .env file out of the CRMS folder.")
            sys.exit(0)
        if SetupWizard().exec() != SetupWizard.Accepted:
            sys.exit(0)
        load_dotenv(ENV_PATH, override=True)
    try:
        win = CRMSIntakeStationWindow()
    except (ValueError, OSError):  # an address that isn't allowed, or the certificate file is gone
        from crms_desktop.connect import ConnectDialog

        QMessageBox.warning(None, "CRMS", "The saved server settings can't be used. Choose the server again.")
        if ConnectDialog(os.getenv("CRMS_API_URL", "")).exec() != ConnectDialog.Accepted:
            sys.exit(0)
        win = CRMSIntakeStationWindow()
    if not win.ask_sign_in():
        sys.exit(0)
    sys.exit(app.exec())
