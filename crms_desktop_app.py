"""Start the CRMS desktop app: the sign-in window first, then the main window. Code is in crms_desktop."""

import sys

from dotenv import load_dotenv
from PySide6.QtWidgets import QApplication, QMessageBox

load_dotenv()

from crms_desktop.window import CRMSIntakeStationWindow  # noqa: E402

if __name__ == "__main__":
    app = QApplication(sys.argv)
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
