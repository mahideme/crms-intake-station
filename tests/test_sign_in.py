"""Sign-in window, first-time password change, session end, and plain-language errors."""

import os

import httpx
import pytest

pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from crms_desktop.messages import NO_SERVER, friendly_error, is_signed_out  # noqa: E402
from crms_desktop.sign_in import SignInDialog  # noqa: E402
from crms_service_client import CRMSApiError, SessionInfo  # noqa: E402


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from PySide6.QtCore import QSettings
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path))
    return QApplication.instance() or QApplication([])


class FakeClient:
    base_url = "http://127.0.0.1:8000"

    def __init__(self, login_result=None, change_error=None):
        self.login_result, self.change_error = login_result, change_error
        self.changed, self.logged_out, self._token = [], 0, None

    def login(self, username, password):
        if isinstance(self.login_result, Exception):
            raise self.login_result
        return self.login_result

    def change_password(self, current, new):
        if self.change_error:
            raise self.change_error
        self.changed.append((current, new))

    def logout(self):
        self.logged_out += 1


KEEP = []  # dialogs stay alive until their worker threads have cleaned up


def wait_for(app, cond, dlg=None, timeout_ms=3000):
    from PySide6.QtCore import QDeadlineTimer
    if dlg is not None:
        KEEP.append(dlg)
    deadline = QDeadlineTimer(timeout_ms)
    while not (cond() and (dlg is None or not dlg.runner._threads)) and not deadline.hasExpired():
        app.processEvents()
    assert cond()


def session(must_change=False):
    return SessionInfo("t", "u1", "emp1", "Emp One", "employee", "ABY", must_change)


def test_errors_are_plain_words():
    assert friendly_error(CRMSApiError(401, "Invalid credentials"))[0] == "Wrong user name or password."
    assert "15 minutes" in friendly_error(CRMSApiError(423, "Account temporarily locked due to failed attempts"))[0]
    text, details = friendly_error(CRMSApiError(500, "boom", "abc123"))
    assert "HTTP" not in text and "abc123" in details
    assert friendly_error(httpx.ConnectError("[WinError 10061] refused"))[0] == NO_SERVER
    text, _ = friendly_error(CRMSApiError(422, [{"loc": ["body", "area_code"], "msg": "too long"}]))
    assert "area code: too long" in text
    assert "database" in friendly_error(CRMSApiError(503, {"status": "error", "problems": ["database: X"]}))[0]
    assert friendly_error(CRMSApiError(409, "That year already has a record"))[0] == "That year already has a record"
    assert is_signed_out(CRMSApiError(401, "Session timed out due to inactivity"))
    assert not is_signed_out(CRMSApiError(403, "Region access denied"))


def test_wrong_password_shows_message_in_the_window(app):
    dlg = SignInDialog(FakeClient(CRMSApiError(401, "Invalid credentials")))
    dlg.user_edit.setText("emp1")
    dlg.pass_edit.setText("bad")
    dlg.on_sign_in()
    wait_for(app, lambda: dlg.sign_in_btn.isEnabled(), dlg)
    assert dlg.sign_in_error.text() == "Wrong user name or password." and dlg.session is None
    dlg.user_edit.clear()
    dlg.on_sign_in()
    assert dlg.sign_in_error.text() == "Type your user name and password."


def test_temporary_password_must_be_changed(app):
    client = FakeClient(session(must_change=True))
    dlg = SignInDialog(client)
    dlg.user_edit.setText("emp1")
    dlg.pass_edit.setText("temporary-pw")
    dlg.on_sign_in()
    wait_for(app, lambda: dlg.pages.currentIndex() == 1, dlg)
    dlg.new_pass_edit.setText("short")
    dlg.on_save_password()
    assert "10 characters" in dlg.new_pass_error.text()
    dlg.new_pass_edit.setText("a-good-password")
    dlg.again_pass_edit.setText("a-different-one")
    dlg.on_save_password()
    assert "not the same" in dlg.new_pass_error.text()
    dlg.again_pass_edit.setText("a-good-password")
    dlg.on_save_password()
    wait_for(app, lambda: dlg.result() == dlg.DialogCode.Accepted, dlg)
    assert client.changed == [("temporary-pw", "a-good-password")]
    assert dlg.session.must_change_password is False


def test_cancelling_the_password_change_signs_out(app):
    client = FakeClient(session(must_change=True))
    dlg = SignInDialog(client)
    dlg.user_edit.setText("emp1")
    dlg.pass_edit.setText("temporary-pw")
    dlg.on_sign_in()
    wait_for(app, lambda: dlg.pages.currentIndex() == 1, dlg)
    dlg.reject()
    assert client.logged_out == 1 and dlg.session is None


def test_last_user_name_is_remembered(app):
    dlg = SignInDialog(FakeClient(session()))
    dlg.user_edit.setText("emp1")
    dlg.pass_edit.setText("pw-123456789")
    dlg.on_sign_in()
    wait_for(app, lambda: dlg.result() == dlg.DialogCode.Accepted, dlg)
    assert SignInDialog(FakeClient()).user_edit.text() == "emp1"


def test_session_timeout_returns_to_sign_in(app, monkeypatch):
    from crms_desktop.window import CRMSIntakeStationWindow

    win = CRMSIntakeStationWindow()
    monkeypatch.setattr(win, "on_check_health", lambda: None)
    win._on_login_ok(session())
    assert "Emp One" in win.session_label.text() and "Employee" in win.session_label.text()
    notices = []
    monkeypatch.setattr(win, "ask_sign_in", lambda notice="": notices.append(notice) or True)
    win._on_error(CRMSApiError(401, "Session timed out due to inactivity"))
    assert win.session is None and "30 minutes" in notices[0]
    win.client.close()
    win.deleteLater()
    app.processEvents()


def test_try_crms_signs_in_with_one_click(app, monkeypatch):
    monkeypatch.setenv("CRMS_TRY_PASSWORD", "sample-password")
    client, used = FakeClient(session()), []
    monkeypatch.setattr(client, "login", lambda *who: used.append(who) or session())
    dlg = SignInDialog(client)
    dlg.settings.setValue("last_user", "real.person")
    dlg.try_buttons["emp1"].click()
    wait_for(app, lambda: dlg.result() == dlg.DialogCode.Accepted, dlg)
    assert used == [("emp1", "sample-password")]
    assert dlg.settings.value("last_user") == "real.person"  # the normal sign-in window is not changed


def test_sample_sign_in_is_hidden_normally(app, monkeypatch):
    monkeypatch.delenv("CRMS_TRY_PASSWORD", raising=False)
    assert not hasattr(SignInDialog(FakeClient()), "try_buttons")


def test_no_server_on_this_pc_points_to_try_crms():
    def error(url):
        return httpx.ConnectError("refused", request=httpx.Request("GET", url))
    assert "Try CRMS" in friendly_error(error("http://127.0.0.1:8000/x"))[0]
    assert friendly_error(error("https://office-pc:8000/x"))[0] == NO_SERVER
