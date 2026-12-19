"""Settings read from the environment, and fixed limits."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv(
    "CRMS_DATABASE_URL",
    os.environ["DATABASE_URL"],
)
STORAGE_ROOT = Path(os.getenv("CRMS_STORAGE_ROOT", r"C:\CRMS_Data"))
ORIGINALS_DIR = STORAGE_ROOT / "originals"
ORGANIZED_DIR = STORAGE_ROOT / "organized"
STAGING_DIR = STORAGE_ROOT / "staging"
PREVIEW_CACHE_DIR = STORAGE_ROOT / "previews"

for folder in (ORIGINALS_DIR, ORGANIZED_DIR, STAGING_DIR, PREVIEW_CACHE_DIR):
    folder.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".pdf"}
SESSION_MAX_HOURS = 8
SESSION_IDLE_MINUTES = 30
LOCKOUT_THRESHOLD = 5
LOCKOUT_MINUTES = 15

MIN_PASSWORD_LENGTH = 10

USER_ROLES = {"organizer", "employee", "admin"}

MIN_FREE_DISK_BYTES = 2 * 1024**3
