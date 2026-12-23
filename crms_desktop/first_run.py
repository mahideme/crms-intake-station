"""First-time setup steps, used by the setup wizard (no Qt here, so they can be tested on their own).

On the main PC: create the database, run the migrations, create the crms_app login with a random password,
make the bank key, write .env and add the first admin. On another office PC: write .env with the server's
address and certificate. The PostgreSQL owner password is used once and never saved.
"""

from __future__ import annotations

import importlib.util
import os
import re
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

from crms_service_client import LOOPBACK

APP_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = APP_ROOT / ".env"
DB_NAME_RE = re.compile(r"[a-z_][a-z0-9_]{0,62}")
LOCAL_API_URL = "http://127.0.0.1:8000"
CERT_PATH = APP_ROOT / "certs" / "crms.crt"
KEY_PATH = APP_ROOT / "certs" / "crms.key"


def serves_network(app_root: Path = APP_ROOT) -> bool:
    """The installer made a certificate: the server listens on the office network, HTTPS only."""
    return (app_root / "certs" / "crms.crt").exists() and (app_root / "certs" / "crms.key").exists()


def local_api_url(app_root: Path = APP_ROOT) -> str:
    return "https://127.0.0.1:8000" if serves_network(app_root) else LOCAL_API_URL


def is_this_pc(url: str) -> bool:
    return urlsplit(url).hostname in LOOPBACK


def server_url(typed: str) -> str:
    """'MAINPC' -> 'https://MAINPC:8000'. ValueError (in plain words) if it can't be an address."""
    text = typed.strip().rstrip("/")
    bare = re.sub(r"^https?://", "", text, flags=re.IGNORECASE)
    match = re.fullmatch(r"([A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?)(?::([0-9]{1,5}))?", bare)
    if not match:
        raise ValueError("That is not a computer name or address. Type it like MAINPC or 192.168.1.20.")
    return f"https://{match[1]}:{match[2] or 8000}"


def save_connection(url: str, cert: str, env_path: Path = ENV_PATH, app_root: Path = APP_ROOT) -> str:
    """Remember the server in .env, keeping every other line. Returns the certificate path now in use.

    Another PC's certificate is kept as certs/main-pc.crt: certs/crms.crt may be this PC's own."""
    own = app_root / "certs" / "crms.crt"
    if cert and Path(cert).resolve() != own.resolve():
        target = app_root / "certs" / "main-pc.crt"
        target.parent.mkdir(parents=True, exist_ok=True)
        if Path(cert).resolve() != target.resolve():
            shutil.copyfile(cert, target)
        cert = str(target)
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    out = [ln for ln in lines if not ln.strip().startswith(("CRMS_API_URL=", "CRMS_API_CA="))]
    out.append(f"CRMS_API_URL={url}")
    os.environ["CRMS_API_URL"] = url
    if cert:
        out.append(f"CRMS_API_CA={cert}")
        os.environ["CRMS_API_CA"] = cert
    else:
        os.environ.pop("CRMS_API_CA", None)
    tmp = env_path.with_suffix(".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, env_path)
    return cert


def needs_setup(env_path: Path = ENV_PATH) -> bool:
    """No .env and no server address in the environment: this PC was never set up."""
    return not env_path.exists() and not os.getenv("CRMS_API_URL")


@dataclass
class HostSettings:
    pg_password: str
    data_folder: str
    admin_username: str
    admin_full_name: str
    admin_password: str
    bank_key: str
    pg_host: str = "127.0.0.1"
    pg_port: int = 5432
    pg_user: str = "postgres"
    db_name: str = "crms_db"
    app_password: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    backup_password: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    backup_folder: str = ""

    def url(self, user: str, password: str, database: str) -> str:
        from sqlalchemy.engine import URL

        return URL.create("postgresql+psycopg", username=user, password=password, host=self.pg_host,
                          port=self.pg_port, database=database).render_as_string(hide_password=False)

    @property
    def owner_url(self) -> str:
        return self.url(self.pg_user, self.pg_password, self.db_name)

    @property
    def app_url(self) -> str:
        return self.url("crms_app", self.app_password, self.db_name)

    @property
    def backup_url(self) -> str:
        return self.url("crms_backup", self.backup_password, self.db_name)


def _libpq(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def check_postgres(s: HostSettings) -> Optional[str]:
    """None if the PostgreSQL owner can sign in; otherwise the reason in plain words."""
    import psycopg

    try:
        with psycopg.connect(_libpq(s.url(s.pg_user, s.pg_password, "postgres")), connect_timeout=5):
            return None
    except psycopg.OperationalError as exc:
        text = str(exc)
        if "password authentication failed" in text:
            return "PostgreSQL didn't accept that password."
        if "Connection refused" in text or "could not connect" in text or "timeout" in text:
            return (f"PostgreSQL isn't answering on {s.pg_host}:{s.pg_port}. "
                    "Check that PostgreSQL is installed and its service is running.")
        return f"Can't sign in to PostgreSQL: {text.strip()}"


def create_database(s: HostSettings) -> bool:
    """Create the database if it doesn't exist. True if it was created."""
    import psycopg
    from psycopg import sql

    if not DB_NAME_RE.fullmatch(s.db_name):
        raise ValueError("The database name may use only small letters, digits and _.")
    with psycopg.connect(_libpq(s.url(s.pg_user, s.pg_password, "postgres")), autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (s.db_name,)).fetchone():
            return False
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(s.db_name)))
        return True


def run_migrations(s: HostSettings) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(APP_ROOT / "alembic.ini"))
    cfg.cmd_opts = type("Opts", (), {"x": [f"url={s.owner_url}"]})()
    command.upgrade(cfg, "head")


def create_app_login(s: HostSettings) -> None:
    """create_app_role.sql, then give crms_app the new random password."""
    import psycopg
    from psycopg import sql

    with psycopg.connect(_libpq(s.owner_url), autocommit=True) as conn:
        conn.execute((APP_ROOT / "create_app_role.sql").read_text(encoding="utf-8"))
        conn.execute(sql.SQL("ALTER ROLE crms_app PASSWORD {}").format(sql.Literal(s.app_password)))


def host_env_text(s: HostSettings, app_root: Path = APP_ROOT) -> str:
    # With a certificate the server answers HTTPS only, also to this PC: trust our own certificate.
    ca = f"CRMS_API_CA={app_root / 'certs' / 'crms.crt'}\n" if serves_network(app_root) else ""
    return (
        "# Written by the CRMS setup wizard. Keep this file private: it holds passwords and the bank key.\n"
        f"DATABASE_URL={s.app_url}\n"
        f"CRMS_STORAGE_ROOT={s.data_folder}\n"
        f"CRMS_API_URL={local_api_url(app_root)}\n"
        f"{ca}"
        f"CRMS_BANK_KEY={s.bank_key}\n"
        f"CRMS_BACKUP_DATABASE_URL={s.backup_url}\n"
        + (f"CRMS_BACKUP_DEST={s.backup_folder}\n" if s.backup_folder else "")
    )


def client_env_text(api_url: str, ca_path: str) -> str:
    return (
        "# Written by the CRMS setup wizard on an office PC that uses the main CRMS PC.\n"
        f"CRMS_API_URL={api_url}\n"
        f"CRMS_API_CA={ca_path}\n"
    )


def sync_local_env(env_path: Path = ENV_PATH, app_root: Path = APP_ROOT) -> bool:
    """Main PC only: point CRMS_API_URL/CRMS_API_CA at this PC's server as it runs now (http, or https once
    the installer made a certificate). Run by the installer, so switching the network answer keeps the app
    connected. Office PCs (another address) and other lines are left alone. True if the file changed."""
    if not env_path.exists():
        return False
    lines = env_path.read_text(encoding="utf-8").splitlines()
    local = {"http://127.0.0.1:8000", "https://127.0.0.1:8000"}
    if not any(line.strip() in {f"CRMS_API_URL={u}" for u in local} for line in lines):
        return False
    cert = str(app_root / "certs" / "crms.crt")
    out = [ln for ln in lines if ln != f"CRMS_API_CA={cert}"]
    i = next(i for i, ln in enumerate(out) if ln.strip().startswith("CRMS_API_URL="))
    out[i] = f"CRMS_API_URL={local_api_url(app_root)}"
    if serves_network(app_root):
        out.insert(i + 1, f"CRMS_API_CA={cert}")
    if out == lines:
        return False
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return True


def set_env_value(key: str, value: str, env_path: Path = ENV_PATH) -> None:
    """Add or change one KEY=value line of .env, keeping every other line as it is."""
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    out = [ln for ln in lines if not ln.strip().startswith(f"{key}=")]
    at = next((i for i, ln in enumerate(lines) if ln.strip().startswith(f"{key}=")), len(out))
    out.insert(min(at, len(out)), f"{key}={value}")
    tmp = env_path.with_suffix(".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, env_path)


def create_backup_login(owner_url: str, password: str) -> None:
    """crms_backup: a login that can only read (for pg_dump at night), with the given password."""
    import psycopg
    from psycopg import sql

    with psycopg.connect(_libpq(owner_url), autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'crms_backup'").fetchone():
            conn.execute("CREATE ROLE crms_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION")
        conn.execute(sql.SQL("ALTER ROLE crms_backup PASSWORD {}").format(sql.Literal(password)))
        if conn.info.server_version >= 140000:
            conn.execute("GRANT pg_read_all_data TO crms_backup")
        else:
            conn.execute("GRANT USAGE ON SCHEMA public TO crms_backup")
            conn.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO crms_backup")
            conn.execute("GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO crms_backup")


def write_env(text: str, env_path: Path = ENV_PATH) -> None:
    """Never overwrites: a second setup must not lose an existing bank key or password."""
    with open(env_path, "x", encoding="utf-8") as f:
        f.write(text)


def create_admin(s: HostSettings) -> None:
    os.environ["DATABASE_URL"] = s.app_url  # crms.db reads these when first imported
    os.environ["CRMS_STORAGE_ROOT"] = s.data_folder
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    spec = importlib.util.spec_from_file_location("create_admin", APP_ROOT / "scripts" / "create_admin.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine(s.app_url)
    try:
        with Session(engine) as db:
            result = module.create_first_admin(db, s.admin_username, s.admin_full_name, s.admin_password)
            if isinstance(result, str):
                raise ValueError(result)
            db.commit()
    finally:
        engine.dispose()


def install_certificate(source: str, app_root: Path = APP_ROOT) -> str:
    """Copy the main PC's crms.crt next to the app; returns where it now is."""
    target = app_root / "certs" / "crms.crt"
    target.parent.mkdir(parents=True, exist_ok=True)
    if Path(source).resolve() != target.resolve():
        shutil.copyfile(source, target)
    return str(target)


def set_up_main_pc(s: HostSettings, report: Callable[[str], None]) -> None:
    """All main-PC steps in order. Safe to retry after a failure: each step checks what's already there."""
    report("Checking PostgreSQL…")
    problem = check_postgres(s)
    if problem:
        raise RuntimeError(problem)
    Path(s.data_folder).mkdir(parents=True, exist_ok=True)
    report("Creating the database…" if create_database(s) else f"Database {s.db_name} already exists, using it.")
    report("Creating the tables…")
    run_migrations(s)
    report("Creating the app's own database login…")
    create_app_login(s)
    report("Creating the backup login (read-only)…")
    create_backup_login(s.owner_url, s.backup_password)
    if s.backup_folder:
        try:
            Path(s.backup_folder).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            report(f"Can't use {s.backup_folder} for backups ({exc.strerror}); set the backup folder later.")
            s.backup_folder = ""
    report("Adding the first admin…")
    try:
        create_admin(s)
    except ValueError as exc:
        if not str(exc).startswith("An admin already exists"):
            raise
        report("This database already has an admin: sign in as that admin (your new admin wasn't added).")
    report("Saving the settings…")
    write_env(host_env_text(s))
    report("Done.")


def server_answers(seconds: float, url: str = "") -> bool:
    """True once the API on this PC answers /health (the installer's task picks up a new .env within 10 s)."""
    import time

    import httpx

    url = url or local_api_url()
    import ssl

    verify = ssl.create_default_context(cafile=str(CERT_PATH)) if url.startswith("https://") else True
    deadline = time.monotonic() + seconds
    while True:
        try:
            if httpx.get(f"{url}/health", timeout=3, verify=verify).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)


def ensure_server(report: Callable[[str], None]) -> None:
    report("Waiting for the CRMS server…")
    if server_answers(20):
        report("The CRMS server is running.")
        return
    report("Starting the CRMS server…")
    start_local_server()
    if server_answers(40):
        report("The CRMS server is running.")
    else:
        report("The CRMS server didn't answer yet. If signing in fails, restart this computer, "
               f"or look at {APP_ROOT / 'logs' / 'api.log'}.")


def start_local_server() -> None:
    """Start the API on this PC in the background (the installer also starts it at every boot)."""
    logs = APP_ROOT / "logs"
    logs.mkdir(exist_ok=True)
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS  # type: ignore[attr-defined]
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    with open(logs / "api.log", "ab") as log:
        net = ["--host", "0.0.0.0", "--ssl-certfile", str(CERT_PATH), "--ssl-keyfile", str(KEY_PATH)] \
            if serves_network() else ["--host", "127.0.0.1"]
        subprocess.Popen([str(python), "-m", "uvicorn", "main:app", *net, "--port", "8000", "--no-access-log"],
                         cwd=APP_ROOT, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
