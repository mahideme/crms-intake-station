"""Settings read from the environment, and fixed limits."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("CRMS_DATABASE_URL") or os.getenv("DATABASE_URL") or ""
STORAGE_ROOT = Path(os.getenv("CRMS_STORAGE_ROOT", r"C:\CRMS_Data"))
LOG_DIR = Path(os.getenv("CRMS_LOG_DIR", str(STORAGE_ROOT / "logs")))
ORIGINALS_DIR = STORAGE_ROOT / "originals"
ORGANIZED_DIR = STORAGE_ROOT / "organized"
STAGING_DIR = STORAGE_ROOT / "staging"
PREVIEW_CACHE_DIR = STORAGE_ROOT / "previews"



def check_settings() -> list[str]:
    """Problems that stop the API from starting, in plain words (audit T2-8). Empty means OK."""
    problems = []
    if not DATABASE_URL:
        problems.append("DATABASE_URL is not set; put it in .env (see .env.example).")
    for folder in (ORIGINALS_DIR, ORGANIZED_DIR, STAGING_DIR, PREVIEW_CACHE_DIR, LOG_DIR):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / ".write_test"
            probe.write_bytes(b"")
            probe.unlink()
        except OSError as exc:
            problems.append(f"Cannot write to {folder}: {exc.strerror or exc}. Check CRMS_STORAGE_ROOT.")
    return problems


MAX_UPLOAD_BYTES = 25 * 1024 * 1024

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".pdf"}
SESSION_MAX_HOURS = 8
SESSION_IDLE_MINUTES = 30
LOCKOUT_THRESHOLD = 5
LOCKOUT_MINUTES = 15

MIN_PASSWORD_LENGTH = 10

USER_ROLES = {"organizer", "employee", "admin"}

MIN_FREE_DISK_BYTES = 2 * 1024**3

# Annual records: this year and this many earlier years can still be edited (audit T3-1).
EDITABLE_YEARS_BACK = 2


_problems = check_settings()
if _problems:
    raise RuntimeError("CRMS cannot start:\n- " + "\n- ".join(_problems))
