"""Start the CRMS intake desktop app. The code lives in the crms_desktop package."""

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
        QMessageBox.critical(None, "CRMS cannot start", f"{exc}\nCheck CRMS_API_URL in .env.")
        sys.exit(1)
    win.show()
    sys.exit(app.exec())
