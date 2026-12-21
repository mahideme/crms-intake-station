"""First-time setup: database, tables, app login, first admin and .env, as the setup wizard runs them."""

import os
import uuid

import psycopg
import pytest
from sqlalchemy.engine import make_url

from crms_desktop import first_run
from tests.conftest import TEST_DB_URL, libpq_url


@pytest.fixture
def settings(tmp_path):
    url = make_url(TEST_DB_URL)
    name = f"crms_setup_{uuid.uuid4().hex[:8]}"
    s = first_run.HostSettings(pg_password=url.password or "", data_folder=str(tmp_path / "data"),
                               admin_username="boss", admin_full_name="The Boss", admin_password="a-good-password",
                               bank_key="k" * 43, pg_host=url.host or "127.0.0.1", pg_port=url.port or 5432,
                               pg_user=url.username or "postgres", db_name=name)
    owner = s.url(s.pg_user, s.pg_password, "postgres")
    yield s
    with psycopg.connect(libpq_url(owner), autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def test_main_pc_setup_end_to_end(settings, tmp_path, monkeypatch):
    for name in ("DATABASE_URL", "CRMS_STORAGE_ROOT"):  # create_admin sets these; put them back afterwards
        monkeypatch.setenv(name, os.environ.get(name, ""))
    env = tmp_path / ".env"
    monkeypatch.setattr(first_run, "ENV_PATH", env)
    monkeypatch.setattr(first_run, "write_env", lambda text: env.write_text(text))
    lines = []
    first_run.set_up_main_pc(settings, lines.append)

    text = env.read_text()
    saved_url = text.split("DATABASE_URL=")[1].splitlines()[0]
    assert saved_url == settings.app_url and make_url(saved_url).username == "crms_app"
    assert make_url(saved_url).password != settings.pg_password
    assert f"CRMS_BANK_KEY={settings.bank_key}" in text and "CRMS_API_URL=http://127.0.0.1:8000" in text
    with psycopg.connect(libpq_url(settings.app_url)) as conn:  # the app login works and sees the admin
        assert conn.execute("SELECT role, must_change_password FROM users WHERE username = 'boss'").fetchone() == (
            "admin", False)

    # Running it again on the same database is safe: no second database, no second admin.
    settings.app_password = "another-random-pw"
    first_run.set_up_main_pc(settings, lines.append)
    assert any("already exists" in line for line in lines)
    assert any("already has an admin" in line for line in lines)


def test_wrong_postgres_password_is_plain(settings):
    settings.pg_password = "certainly-wrong"
    assert first_run.check_postgres(settings) == "PostgreSQL didn't accept that password."


def test_bad_database_name_refused(settings):
    settings.db_name = "crms; drop"
    with pytest.raises(ValueError):
        first_run.create_database(settings)


def test_env_is_never_overwritten(tmp_path):
    env = tmp_path / ".env"
    env.write_text("CRMS_BANK_KEY=keep-me\n")
    with pytest.raises(FileExistsError):
        first_run.write_env("CRMS_BANK_KEY=new\n", env)
    assert env.read_text() == "CRMS_BANK_KEY=keep-me\n"


def test_needs_setup_only_without_env(tmp_path, monkeypatch):
    monkeypatch.delenv("CRMS_API_URL", raising=False)
    assert first_run.needs_setup(tmp_path / ".env")
    (tmp_path / ".env").write_text("x")
    assert not first_run.needs_setup(tmp_path / ".env")


def test_other_pc_env_and_certificate(tmp_path):
    cert = tmp_path / "from-usb.crt"
    cert.write_text("CERT")
    placed = first_run.install_certificate(str(cert), tmp_path / "app")
    assert open(placed).read() == "CERT"
    text = first_run.client_env_text("https://MAINPC:8000", placed)
    assert "CRMS_API_URL=https://MAINPC:8000" in text and f"CRMS_API_CA={placed}" in text
    assert "DATABASE_URL" not in text and os.path.basename(placed) == "crms.crt"


def test_ensure_server_starts_it_only_when_not_running(monkeypatch):
    answers, started, lines = [False, True], [], []
    monkeypatch.setattr(first_run, "server_answers", lambda seconds: answers.pop(0))
    monkeypatch.setattr(first_run, "start_local_server", lambda: started.append(1))
    first_run.ensure_server(lines.append)
    assert started == [1] and lines[-1] == "The CRMS server is running."
    answers[:] = [True]
    first_run.ensure_server(lines.append)
    assert started == [1]


def test_main_pc_that_serves_the_network_uses_https_to_itself(tmp_path):
    s = first_run.HostSettings(pg_password="x", data_folder=str(tmp_path / "data"), admin_username="a",
                               admin_full_name="A", admin_password="p" * 12, bank_key="k")
    assert "CRMS_API_URL=http://127.0.0.1:8000" in first_run.host_env_text(s, tmp_path)
    (tmp_path / "certs").mkdir()
    (tmp_path / "certs" / "crms.crt").write_text("c")
    (tmp_path / "certs" / "crms.key").write_text("k")
    text = first_run.host_env_text(s, tmp_path)
    assert "CRMS_API_URL=https://127.0.0.1:8000" in text
    assert f"CRMS_API_CA={tmp_path / 'certs' / 'crms.crt'}" in text


def test_sync_local_env_follows_network_answer(tmp_path):
    env = tmp_path / ".env"
    env.write_text("DATABASE_URL=x\nCRMS_API_URL=http://127.0.0.1:8000\nCRMS_BANK_KEY=k\n", encoding="utf-8")
    assert not first_run.sync_local_env(env, tmp_path)  # no certificate: already right
    (tmp_path / "certs").mkdir()
    (tmp_path / "certs" / "crms.crt").write_text("c")
    (tmp_path / "certs" / "crms.key").write_text("k")
    assert first_run.sync_local_env(env, tmp_path)
    cert = tmp_path / "certs" / "crms.crt"
    assert env.read_text(encoding="utf-8") == (
        f"DATABASE_URL=x\nCRMS_API_URL=https://127.0.0.1:8000\nCRMS_API_CA={cert}\nCRMS_BANK_KEY=k\n")
    assert not first_run.sync_local_env(env, tmp_path)  # second run changes nothing
    (tmp_path / "certs" / "crms.crt").rename(tmp_path / "certs" / "crms.crt.off")
    assert first_run.sync_local_env(env, tmp_path)
    assert env.read_text(encoding="utf-8") == "DATABASE_URL=x\nCRMS_API_URL=http://127.0.0.1:8000\nCRMS_BANK_KEY=k\n"


def test_sync_local_env_leaves_office_pcs_alone(tmp_path):
    env = tmp_path / ".env"
    text = "CRMS_API_URL=https://MAINPC:8000\nCRMS_API_CA=C:\\certs\\crms.crt\n"
    env.write_text(text, encoding="utf-8")
    assert not first_run.sync_local_env(env, tmp_path)
    assert env.read_text(encoding="utf-8") == text
    assert not first_run.sync_local_env(tmp_path / "missing.env", tmp_path)
