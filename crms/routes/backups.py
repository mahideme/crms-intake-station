"""Backups from the admin's Settings screen: where they go, how the last one went, and "Back up now".

The work is done by scripts/maintenance.py backup, the same program the nightly task runs. The folder is on
this computer (the main one) and is kept in .env, where that program reads it.
"""

import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

from dotenv import dotenv_values
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from crms.config import DATABASE_URL, STORAGE_ROOT
from crms.db import User
from crms.routes.session import last_backup
from crms.schemas import BackupFolderRequest
from crms.security import audit, get_current_user, get_db, require_role
from crms_desktop import first_run

router = APIRouter()
_running: Optional[subprocess.Popen] = None
_lock = threading.Lock()


def _settings() -> dict:
    """This installation's .env; empty when the server runs without it (Try CRMS), so another copy's isn't changed."""
    env = dotenv_values(first_run.ENV_PATH, interpolate=False) if first_run.ENV_PATH.exists() else {}
    return env if DATABASE_URL in (env.get("CRMS_DATABASE_URL"), env.get("DATABASE_URL")) else {}


def _view() -> dict:
    env = _settings()
    return {"available": bool(env.get("CRMS_BACKUP_DATABASE_URL")), "folder": env.get("CRMS_BACKUP_DEST") or "",
            "running": _running is not None and _running.poll() is None, "last": last_backup()}


def _require_available() -> dict:
    view = _view()
    if not view["available"]:
        raise HTTPException(status_code=409, detail="Backups need the installed CRMS: run Install CRMS on the main "
                                                    "computer once. Try CRMS has no backups.")
    return view


@router.get("/admin/backup")
def backup_status(user: User = Depends(get_current_user)):
    require_role(user, {"admin"})
    return _view()


@router.post("/admin/backup/folder")
def set_backup_folder(payload: BackupFolderRequest, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    require_role(user, {"admin"})
    before = _require_available()["folder"]
    folder = Path(payload.folder.strip())
    if not folder.is_absolute():
        raise HTTPException(status_code=422, detail="Type the whole folder, like E:\\CRMS_Backups")
    if folder.resolve().is_relative_to(STORAGE_ROOT.resolve()):
        raise HTTPException(status_code=422, detail="Choose a folder outside the one where CRMS keeps its photos")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".crms_write_test"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        raise HTTPException(status_code=422, detail=f"The main computer can't save in {folder}. "
                                                    "Is the drive connected to it?") from exc
    first_run.set_env_value("CRMS_BACKUP_DEST", str(folder), first_run.ENV_PATH)
    audit(db, user.user_id, "BACKUP_FOLDER_CHANGED", "backup", "folder", before={"folder": before},
          after={"folder": str(folder)})
    db.commit()
    return _view()


@router.post("/admin/backup/run")
def run_backup(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Starts a backup and returns at once; GET /admin/backup says when it has finished."""
    global _running
    require_role(user, {"admin"})
    if not _require_available()["folder"]:
        raise HTTPException(status_code=409, detail="Choose the backup folder first")
    with _lock:  # two admins pressing the button together start one backup
        if _view()["running"]:
            raise HTTPException(status_code=409, detail="A backup is already running")
        logs = first_run.APP_ROOT / "logs"
        logs.mkdir(exist_ok=True)
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # type: ignore[attr-defined]
        with open(logs / "backup.log", "ab") as log:
            _running = subprocess.Popen(
                [sys.executable, str(first_run.APP_ROOT / "scripts" / "maintenance.py"), "backup"],
                cwd=first_run.APP_ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=flags)
    audit(db, user.user_id, "BACKUP_STARTED", "backup", "run")
    db.commit()
    return _view()
