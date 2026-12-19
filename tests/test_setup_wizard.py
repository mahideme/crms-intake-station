"""The setup wizard's pages: routing, checks before Next, and the run page (setup steps mocked)."""

import os

import pytest

pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDeadlineTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from crms_desktop import first_run, setup_wizard  # noqa: E402

KEEP = []


@pytest.fixture
def wiz():
    app = QApplication.instance() or QApplication([])
    w = setup_wizard.SetupWizard()
    KEEP.append(w)
    w.app = app
    return w


def test_main_pc_path_checks_each_page(wiz, monkeypatch):
    monkeypatch.setattr(first_run, "check_postgres", lambda s: None if s.pg_password == "pg" else "bad password")
    assert wiz.intro.nextId() == setup_wizard.DATABASE
    wiz.database.pg_password.setText("nope")
    assert not wiz.database.validatePage() and wiz.database.error.text() == "bad password"
    wiz.database.pg_password.setText("pg")
    assert wiz.database.validatePage()

    wiz.admin.username.setText("boss")
    wiz.admin.full_name.setText("The Boss")
    wiz.admin.password.setText("a-good-password")
    wiz.admin.again.setText("different-password")
    assert not wiz.admin.validatePage() and "not the same" in wiz.admin.error.text()
    wiz.admin.again.setText("a-good-password")
    assert wiz.admin.validatePage()

    assert not wiz.bank_key.isComplete()  # must tick "I saved a copy"
    wiz.bank_key.confirm.setChecked(True)
    assert wiz.bank_key.isComplete() and len(wiz.bank_key.key) >= 43


def test_run_page_finishes_and_retries(wiz, monkeypatch):
    calls = []

    def fake_setup(settings, report):
        calls.append(settings)
        report("Creating the database…")
        if len(calls) == 1:
            raise RuntimeError("PostgreSQL isn't answering")

    monkeypatch.setattr(first_run, "set_up_main_pc", fake_setup)
    monkeypatch.setattr(first_run, "ensure_server", lambda report: report("The CRMS server is running."))
    wiz.database.pg_password.setText("pg")
    page = wiz.run_page
    page.initializePage()
    wait(wiz.app, lambda: page.retry.isVisible() or not page.runner._threads)
    assert not page.isComplete() and "Setup stopped" in page.error.text()
    page._start()
    wait(wiz.app, lambda: page.isComplete())
    assert len(calls) == 2 and calls[1].bank_key == wiz.bank_key.key
    assert "Creating the database" in page.log.toPlainText()


def test_other_pc_tests_connection_before_saving(wiz, monkeypatch, tmp_path):
    written = []
    monkeypatch.setattr(first_run, "write_env", lambda text: written.append(text))
    monkeypatch.setattr(first_run, "install_certificate", lambda src: str(tmp_path / "crms.crt"))

    class Client:
        def __init__(self, url, timeout, verify):
            self.url = url

        def health(self):
            if "WRONG" in self.url:
                raise __import__("httpx").ConnectError("refused")

        def close(self):
            pass

    monkeypatch.setattr("crms_service_client.CRMSServiceClient", Client)
    wiz.intro.other_pc.setChecked(True)
    assert wiz.intro.nextId() == setup_wizard.OTHER_PC
    page = wiz.other_pc
    page.address.setText("WRONGPC:8000")
    page.cert.setText(str(tmp_path / "x.crt"))
    assert not page.validatePage() and "Can't reach" in page.error.text() and not written
    page.address.setText("MAINPC:8000")
    assert page.validatePage()
    assert "CRMS_API_URL=https://MAINPC:8000" in written[0]


def wait(app, cond, ms=3000):
    deadline = QDeadlineTimer(ms)
    while not cond() and not deadline.hasExpired():
        app.processEvents()
    while any(t.isRunning() for t, _ in list(KEEP[-1].run_page.runner._threads)) and not deadline.hasExpired():
        app.processEvents()
    app.processEvents()
