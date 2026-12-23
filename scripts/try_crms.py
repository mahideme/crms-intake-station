"""Try CRMS on this computer with made-up children: private database, server and app, all in one go.

Started by "Try CRMS.cmd". Everything it makes is in one folder, %LOCALAPPDATA%\\CRMS_try; delete that folder to
start over. It has its own PostgreSQL (from the postgresql-binaries package) on free ports, so it never touches an
installed CRMS or its database. Closing the app stops the server and the database again.

  python scripts/try_crms.py           open CRMS
  python scripts/try_crms.py --check   start everything, sign in once and stop (automatic test)
"""

import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

APP_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_ROOT / "scripts"))

from make_test_data import PASSWORD  # noqa: E402

DB_NAME = "crms_test"


def try_folder() -> Path:
    base = os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "share"
    return Path(os.getenv("CRMS_TRY_FOLDER") or Path(base) / "CRMS_try")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def is_up(api_url: str) -> bool:
    """Any answer counts: /health says 503 on a nearly full disk, and CRMS can still be tried."""
    try:
        return httpx.get(f"{api_url}/health", timeout=3).status_code in (200, 503)
    except httpx.HTTPError:
        return False


class TryOut:
    def __init__(self, folder: Path) -> None:
        import postgresql_binaries

        self.folder = folder
        self.pg_data = folder / "database"
        self.ready = folder / "ready.txt"  # written last, so a first run that was cut short starts over
        self.address = folder / "address.txt"
        self.log = folder / "log.txt"
        self.pg_bin = postgresql_binaries.bin()
        self.pg_port, self.api_url = free_port(), ""
        self.api: subprocess.Popen | None = None

    def saved(self, name: str, make) -> str:
        """A password or key made on the first run and kept in the try-out folder."""
        path = self.folder / name
        if not path.exists():
            path.write_text(make(), encoding="ascii")
        return path.read_text(encoding="ascii").strip()

    def pg_password(self) -> str:
        return self.saved("pg-password.txt", lambda: secrets.token_urlsafe(24))

    def run(self, *command, env=None) -> None:
        # Output goes to a file: PostgreSQL keeps running, and a pipe to it would never close.
        with self.log.open("ab") as log:
            log.write(f"--- {time.strftime('%H:%M:%S')} {' '.join(Path(c).name for c in command)}\n".encode())
            log.flush()
            subprocess.run([str(c) for c in command], cwd=APP_ROOT, env=env or self.pg_env(), stdout=log,
                           stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, check=True, timeout=180)

    def pg_env(self) -> dict[str, str]:
        import PySide6

        # A PC without the Visual C++ runtime: PySide6 brings the same DLLs PostgreSQL needs.
        return {**os.environ, "PATH": f"{os.environ.get('PATH', '')}{os.pathsep}{Path(PySide6.__file__).parent}"}

    def app_env(self) -> dict[str, str]:
        from crms.bank_crypto import new_key

        url = f"postgresql+psycopg://postgres:{self.pg_password()}@127.0.0.1:{self.pg_port}/{DB_NAME}"
        storage = str(self.folder / "test_data")
        return {**os.environ, "CRMS_DATABASE_URL": url, "DATABASE_URL": url, "CRMS_MIGRATE_DATABASE_URL": url,
                "CRMS_STORAGE_ROOT": storage, "CRMS_LOG_DIR": str(self.folder / "logs"),
                "CRMS_BANK_KEY": self.saved("bank-key.txt", new_key), "CRMS_API_URL": self.api_url,
                "CRMS_API_CA": "", "CRMS_TRY_PASSWORD": PASSWORD, "CRMS_TRY_DATA": storage}

    def start_database(self) -> None:
        if not self.ready.exists():
            self.stop_database()
            for name in ("database", "test_data"):
                shutil.rmtree(self.folder / name, ignore_errors=True)
            self.pg_password()
            self.run(self.pg_bin / "initdb", "-D", self.pg_data, "-U", "postgres", "-A", "scram-sha-256",
                     f"--pwfile={self.folder / 'pg-password.txt'}", "--locale=C", "--encoding=UTF8")
            with (self.pg_data / "postgresql.conf").open("a", encoding="utf-8") as conf:
                conf.write("\nlisten_addresses = '127.0.0.1'\nunix_socket_directories = ''\n")
        else:
            self.stop_database()  # left running when the computer or the window was closed
        self.run(self.pg_bin / "pg_ctl", "start", "-w", "-D", self.pg_data, "-l", self.folder / "database-log.txt",
                 "-o", f"-p {self.pg_port}")

    def stop_database(self) -> None:
        if (self.pg_data / "postmaster.pid").exists():
            try:
                self.run(self.pg_bin / "pg_ctl", "stop", "-w", "-m", "fast", "-D", self.pg_data)
            except subprocess.SubprocessError:
                pass  # the file was left behind by a crash; nothing is running

    def prepare_data(self) -> None:
        first = not self.ready.exists()
        if first:
            import psycopg

            with psycopg.connect(host="127.0.0.1", port=self.pg_port, user="postgres", dbname="postgres",
                                 password=self.pg_password(), autocommit=True) as conn:
                conn.execute(f"CREATE DATABASE {DB_NAME}")
        env = self.app_env()
        self.run(sys.executable, "-m", "alembic", "upgrade", "head", env=env)
        if first:
            self.run(sys.executable, "scripts/make_test_data.py", env=env)
            self.ready.write_text("ok", encoding="ascii")

    def start_server(self) -> None:
        port = free_port()
        self.api_url = f"http://127.0.0.1:{port}"
        with self.log.open("ab") as log:
            self.api = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--port", str(port),
                                         "--no-access-log"], cwd=APP_ROOT, env=self.app_env(), stdout=log,
                                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + 90
        while not is_up(self.api_url):
            if self.api.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("the CRMS server didn't start")
            time.sleep(0.3)
        self.address.write_text(self.api_url, encoding="ascii")

    def stop(self) -> None:
        self.address.unlink(missing_ok=True)
        if self.api and self.api.poll() is None:
            self.api.terminate()
            try:
                self.api.wait(15)
            except subprocess.TimeoutExpired:
                self.api.kill()
        self.stop_database()

    def open_app(self) -> None:
        subprocess.run([sys.executable, "crms_desktop_app.py"], cwd=APP_ROOT, env=self.app_env(), check=False)

    def check(self) -> None:
        from crms_service_client import CRMSServiceClient

        for user in ("org1", "emp1", "admin"):
            client = CRMSServiceClient(self.api_url)
            print(f"signed in as {client.login(user, PASSWORD).full_name}")
            client.close()


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(APP_ROOT))
    folder = try_folder()
    folder.mkdir(parents=True, exist_ok=True)
    crms = TryOut(folder)
    running = crms.address.read_text(encoding="ascii") if crms.address.exists() else ""
    if running and is_up(running):  # double-clicked twice: open a second window on the same server
        crms.api_url = running
        crms.open_app()
        return 0
    try:
        print("Starting CRMS..." if crms.ready.exists() else "Making the sample children (first time only)...")
        crms.start_database()
        crms.prepare_data()
        crms.start_server()
        if "--check" in argv:
            crms.check()
        else:
            print("CRMS is open. Leave this window open; it closes by itself when you close CRMS.")
            crms.open_app()
    except (subprocess.SubprocessError, RuntimeError, OSError) as exc:
        print(f"\nCRMS couldn't start: {exc}\nThe details are in {crms.log}")
        return 1
    finally:
        crms.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
