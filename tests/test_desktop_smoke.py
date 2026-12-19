"""T2-2: the desktop window builds and every screen opens (no API needed); runs in CI offscreen."""

import os

import pytest

pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from crms_desktop.window import CRMSIntakeStationWindow  # noqa: E402


def test_window_builds_and_every_section_opens(monkeypatch, tmp_path):
    monkeypatch.setenv("CRMS_API_URL", "http://127.0.0.1:9")
    monkeypatch.chdir(tmp_path)
    app = QApplication.instance() or QApplication([])
    win = CRMSIntakeStationWindow()
    for name in win.NAV_SECTIONS:
        win.switch_section(name)
        assert win.pages[name].isVisibleTo(win)
    win.client.close()
    win.deleteLater()
    app.processEvents()


def test_rejected_url_keeps_the_working_connection(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    app = QApplication.instance() or QApplication([])
    win = CRMSIntakeStationWindow()
    old = win.client
    warnings = []
    monkeypatch.setattr("crms_desktop.views.session.QMessageBox.warning", lambda *a: warnings.append(a))
    win.api_url_edit.setText("http://192.168.1.20:8000")
    win.on_apply_settings()
    assert warnings and win.client is old and not old._client.is_closed
    win.client.close()
    win.deleteLater()
    app.processEvents()
