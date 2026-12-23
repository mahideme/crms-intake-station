"""Upkeep on the main CRMS computer, so nobody needs to type database commands.

  python scripts\\maintenance.py update-database   bring the tables up to date after an update (asks for
                                                   the PostgreSQL "postgres" password only if needed)
  python scripts\\maintenance.py setup-backup [--dest FOLDER]
                                                   the read-only backup login and the backup folder
  python scripts\\maintenance.py backup            what the nightly "CRMS Backup" task runs: back up, check
                                                   the copy, and record the result for the Dashboard

The installer runs the first two after an update and registers the third. Each one only reads .env
from the CRMS folder and never prints a password.
"""

from __future__ import annotations

import argparse
import getpass
import glob
import json
import os
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_ROOT))
sys.path.insert(0, str(APP_ROOT / "scripts"))

from dotenv import load_dotenv  # noqa: E402

from crms_desktop import first_run  # noqa: E402

ENV_PATH = APP_ROOT / ".env"


def _env() -> dict[str, str]:
    if not ENV_PATH.exists():
        raise SystemExit("This computer isn't set up yet: open CRMS once to run the setup.")
    load_dotenv(ENV_PATH, override=True)
    return dict(os.environ)


def _owner_url(app_url: str, password: str) -> str:
    from sqlalchemy.engine import make_url

    return make_url(app_url).set(username="postgres", password=password).render_as_string(hide_password=False)


def _ask_owner_url(app_url: str, why: str) -> str:
    import psycopg

    print(why)
    for _ in range(3):
        password = getpass.getpass('Password of the PostgreSQL user "postgres" (hidden): ')
        url = _owner_url(app_url, password)
        try:
            with psycopg.connect(first_run._libpq(url), connect_timeout=5):
                return url
        except psycopg.OperationalError as exc:
            print("PostgreSQL didn't accept that password." if "password" in str(exc) else f"Can't connect: {exc}")
    raise SystemExit("Stopped after 3 tries. Nothing was changed.")


def database_is_current(app_url: str) -> bool:
    """True if the tables match this version of CRMS (read with the app's own login)."""
    import psycopg
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    head = ScriptDirectory.from_config(Config(str(APP_ROOT / "alembic.ini"))).get_current_head()
    with psycopg.connect(first_run._libpq(app_url), connect_timeout=5) as conn:
        if conn.execute("SELECT to_regclass('public.alembic_version')").fetchone()[0] is None:
            return False  # built before Alembic: the upgrade adopts it
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    return bool(row) and row[0] == head


def update_database(owner_url: str = "") -> int:
    env = _env()
    app_url = env["DATABASE_URL"]
    if database_is_current(app_url) and not owner_url:
        print("The database is up to date.")
        return 0
    owner_url = owner_url or _ask_owner_url(app_url, "This version of CRMS needs to update the database tables.")
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(APP_ROOT / "alembic.ini"))
    cfg.cmd_opts = type("Opts", (), {"x": [f"url={owner_url}"]})()
    command.upgrade(cfg, "head")
    import psycopg

    with psycopg.connect(first_run._libpq(owner_url), autocommit=True) as conn:
        conn.execute((APP_ROOT / "create_app_role.sql").read_text(encoding="utf-8"))
    print("The database is up to date.")
    return 0


def setup_backup(dest: str = "", owner_url: str = "") -> int:
    env = _env()
    if not env.get("CRMS_BACKUP_DATABASE_URL"):
        owner_url = owner_url or _ask_owner_url(env["DATABASE_URL"], "Setting up the nightly backup login.")
        password = secrets.token_urlsafe(24)
        first_run.create_backup_login(owner_url, password)
        from sqlalchemy.engine import make_url

        url = make_url(env["DATABASE_URL"]).set(username="crms_backup", password=password)
        first_run.set_env_value("CRMS_BACKUP_DATABASE_URL", url.render_as_string(hide_password=False), ENV_PATH)
        print("Backup login ready.")
    dest = dest or env.get("CRMS_BACKUP_DEST", "")
    if not dest:
        dest = input("Backup folder, on an external drive or a second disk (e.g. E:\\CRMS_Backups): ").strip()
    if not dest:
        print("No backup folder set. Run this again when the drive is connected.")
        return 1
    Path(dest).mkdir(parents=True, exist_ok=True)
    first_run.set_env_value("CRMS_BACKUP_DEST", dest, ENV_PATH)
    print(f"Backups go to {dest} every night.")
    return 0


def _pg_bin() -> str | None:
    """Windows: the newest C:\\Program Files\\PostgreSQL\\<n>\\bin. Elsewhere pg_dump on PATH."""
    found = glob.glob(r"C:\Program Files\PostgreSQL\*\bin\pg_dump.exe")
    found.sort(key=lambda p: int(Path(p).parent.parent.name) if Path(p).parent.parent.name.isdigit() else 0)
    return str(Path(found[-1]).parent) if found else None


def status_path(env: dict[str, str]) -> Path:
    storage = Path(env.get("CRMS_STORAGE_ROOT", r"C:\CRMS_Data"))
    return Path(env.get("CRMS_LOG_DIR", str(storage / "logs"))) / "last-backup.json"


def backup() -> int:
    env = _env()
    import crms_backup

    started = time.monotonic()
    dest, url = env.get("CRMS_BACKUP_DEST", ""), env.get("CRMS_BACKUP_DATABASE_URL", "")
    if not dest or not url:
        ok, message = False, "Backups are not set up (run Install CRMS again on the main computer)."
    elif not Path(dest).exists():
        ok, message = False, f"The backup folder {dest} isn't there. Is the backup drive connected?"
    else:
        pg = ["--pg-bin", _pg_bin()] if _pg_bin() else []
        try:
            code = crms_backup.main([*pg, "backup", "--dest", dest, "--database-url", url])
            if code == 0:
                code = crms_backup.main([*pg, "verify", "--dest", dest])
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - a full disk or no pg_dump must be recorded too
            print(f"Backup stopped: {exc}", file=sys.stderr)
            code = 1
        ok = code == 0
        message = "Backup made and checked." if ok else "The backup failed; see logs\\backup.log."
    record = {"time": datetime.now(timezone.utc).isoformat(), "ok": ok, "message": message,
              "seconds": round(time.monotonic() - started)}
    path = status_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    record["last_ok"] = record["time"] if ok else previous.get("last_ok")
    path.write_text(json.dumps(record), encoding="utf-8")
    print(message)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("update-database")
    s = sub.add_parser("setup-backup")
    s.add_argument("--dest", default="")
    sub.add_parser("backup")
    args = p.parse_args(argv)
    if args.command == "update-database":
        return update_database()
    if args.command == "setup-backup":
        return setup_backup(args.dest)
    return backup()


if __name__ == "__main__":
    sys.exit(main())
