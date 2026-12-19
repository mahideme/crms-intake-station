"""Start the CRMS intake desktop app. The code lives in the crms_desktop package."""

import sys

from dotenv import load_dotenv
from PySide6.QtWidgets import QApplication

load_dotenv()

from crms_desktop.window import CRMSIntakeStationWindow  # noqa: E402

if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = CRMSIntakeStationWindow()
    win.show()
    sys.exit(app.exec())
