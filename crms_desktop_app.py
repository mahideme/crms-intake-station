"""Start the CRMS desktop app: setup the first time, then the sign-in window, then the main window."""

import sys

from dotenv import load_dotenv
from PySide6.QtWidgets import QApplication, QMessageBox

from crms_desktop.first_run import ENV_PATH, needs_setup

load_dotenv(ENV_PATH)

from crms_desktop.window import CRMSIntakeStationWindow  # noqa: E402

if __name__ == "__main__":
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
    except ValueError as exc:  # e.g. CRMS_API_URL is http:// to another PC
        QMessageBox.critical(None, "CRMS can't start",
                             f"The server address in the settings isn't allowed.\n\n{exc}\n\n"
                             "Ask your admin to check CRMS_API_URL in the .env file.")
        sys.exit(1)
    if not win.ask_sign_in():
        sys.exit(0)
    sys.exit(app.exec())
