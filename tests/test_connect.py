"""Connect to a server: the address box, saving the choice, and the window that tests it first."""

import os
import ssl

import httpx
import pytest

pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDeadlineTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from crms_desktop import connect, first_run  # noqa: E402

KEEP = []


@pytest.fixture(autouse=True)
def keep_env(monkeypatch):
    for key in ("CRMS_API_URL", "CRMS_API_CA"):
        monkeypatch.setenv(key, "")  # save_connection changes these; monkeypatch puts them back


@pytest.mark.parametrize("typed, url", [
    ("MAINPC", "https://MAINPC:8000"),
    (" https://MAINPC:8000/ ", "https://MAINPC:8000"),
    ("http://192.168.1.20", "https://192.168.1.20:8000"),
    ("mainpc.local:9000", "https://mainpc.local:9000"),
])
def test_people_can_type_just_the_name(typed, url):
    assert first_run.server_url(typed) == url


@pytest.mark.parametrize("typed", ["", "main pc", "MAINPC/x", "a\nCRMS_BANK_KEY=x", "user@pc"])
def test_other_text_is_refused(typed):
    with pytest.raises(ValueError, match="computer name"):
        first_run.server_url(typed)


def test_saving_keeps_other_settings_and_this_pcs_own_certificate(tmp_path):
    env, certs = tmp_path / ".env", tmp_path / "certs"
    env.write_text("DATABASE_URL=x\nCRMS_API_URL=http://127.0.0.1:8000\nCRMS_BANK_KEY=k\n", encoding="utf-8")
    certs.mkdir()
    (certs / "crms.crt").write_text("OWN")
    usb = tmp_path / "usb.crt"
    usb.write_text("MAIN")
    saved = first_run.save_connection("https://MAINPC:8000", str(usb), env, tmp_path)
    assert (certs / "crms.crt").read_text() == "OWN" and open(saved).read() == "MAIN"
    assert env.read_text(encoding="utf-8") == (
        f"DATABASE_URL=x\nCRMS_BANK_KEY=k\nCRMS_API_URL=https://MAINPC:8000\nCRMS_API_CA={saved}\n")
    first_run.save_connection("http://127.0.0.1:8000", "", env, tmp_path)
    assert env.read_text(encoding="utf-8") == "DATABASE_URL=x\nCRMS_BANK_KEY=k\nCRMS_API_URL=http://127.0.0.1:8000\n"


@pytest.fixture
def dialog(monkeypatch):
    app = QApplication.instance() or QApplication([])
    saved = []

    class Client:
        def __init__(self, url, timeout=30, verify=None):
            if verify == "photo.jpg":
                raise ssl.SSLError("no certificate")
            self.base_url = url

        def health(self):
            if "WRONG" in self.base_url:
                raise httpx.ConnectError("refused", request=httpx.Request("GET", self.base_url))

        def close(self):
            pass

    monkeypatch.setattr(connect, "CRMSServiceClient", Client)
    monkeypatch.setattr(first_run, "save_connection", lambda url, cert: saved.append((url, cert)) or cert)
    dlg = connect.ConnectDialog("http://127.0.0.1:8000")
    dlg.app, dlg.saved = app, saved
    KEEP.append(dlg)
    return dlg


def press(dlg):
    dlg.on_connect()
    deadline = QDeadlineTimer(5000)
    while dlg.runner._threads and not deadline.hasExpired():
        dlg.app.processEvents()
    dlg.app.processEvents()


def test_only_a_server_that_answers_is_saved(dialog):
    assert dialog.this_pc.isChecked() and not dialog.other_box.isEnabled()
    dialog.other_pc.setChecked(True)
    press(dialog)
    assert "Fill in" in dialog.message.text()
    dialog.address.setText("WRONGPC")
    dialog.cert.setText("crms.crt")
    press(dialog)
    assert "Can't reach" in dialog.message.text() and dialog.client is None and not dialog.saved
    dialog.address.setText("MAINPC")
    dialog.cert.setText("photo.jpg")
    press(dialog)
    assert "not a certificate" in dialog.message.text() and not dialog.saved
    dialog.cert.setText("crms.crt")
    press(dialog)
    assert dialog.saved == [("https://MAINPC:8000", "crms.crt")]
    assert dialog.result() == dialog.DialogCode.Accepted and dialog.client.base_url == "https://MAINPC:8000"


def test_sign_in_window_and_main_window_take_the_new_server(monkeypatch, tmp_path):
    from crms_desktop.sign_in import SignInDialog
    from crms_desktop.window import CRMSIntakeStationWindow

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CRMS_API_URL", "http://127.0.0.1:8000")
    app = QApplication.instance() or QApplication([])
    win = CRMSIntakeStationWindow()
    new = connect.CRMSServiceClient("https://MAINPC:8000")

    class Chosen:
        def __init__(self, url, parent=None):
            self.client = new

        def exec(self):
            return SignInDialog.Accepted

    monkeypatch.setattr("crms_desktop.sign_in.ConnectDialog", Chosen)
    monkeypatch.setattr(SignInDialog, "exec", lambda dlg: dlg.on_connect_to_server() or SignInDialog.Rejected)
    old = win.client
    assert not win.ask_sign_in()
    assert win.client is new and old._client.is_closed
    assert win.server_address_label.text() == "https://MAINPC:8000"
    new.close()
    win.deleteLater()
    app.processEvents()
