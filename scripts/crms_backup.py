"""Backups of the CRMS database and photo store, and a restore drill (audit T0-6).

Three commands:

  backup         Dump the database (pg_dump custom format) and copy new or
                 changed photo files to the backup folder, with a SHA-256
                 manifest and the row counts of the main tables.
  verify         Check the newest backup: the dump is readable and every
                 photo copy still matches its recorded hash.
  restore-drill  Restore the newest dump into a scratch database, compare
                 its row counts with the ones recorded at backup time, and
                 re-check the photo hashes. It never touches the live database.

Examples (Windows, run on the CRMS host PC):

  set CRMS_BACKUP_DATABASE_URL=postgresql://postgres:PASSWORD@127.0.0.1:5432/crms_db
  python scripts\\crms_backup.py backup --dest E:\\CRMS_Backups --storage C:\\CRMS_Data
  python scripts\\crms_backup.py verify --dest E:\\CRMS_Backups
  python scripts\\crms_backup.py restore-drill --dest E:\\CRMS_Backups ^
      --scratch-url postgresql://postgres:PASSWORD@127.0.0.1:5432/postgres

Use a database owner account for backups (crms_app can't read everything).
If pg_dump isn't on PATH, pass --pg-bin "C:\\Program Files\\PostgreSQL\\18\\bin".
Exit code is 0 on success and 1 on any failure, so Task Scheduler can flag it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

# Folders under the storage root that are worth keeping. previews/ and
# staging/ are caches and half-finished uploads, so they are skipped.
PHOTO_FOLDERS = ("originals", "organized")
COUNTED_TABLES = (
    "region_areas",
    "users",
    "children",
    "batches",
    "batch_children",
    "document_photos",
    "unmatched_photos",
    "audit_logs",
)
MIN_DUMPS_KEPT = 7


def _libpq_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def _tool(pg_bin: Optional[str], name: str) -> str:
    if pg_bin:
        exe = Path(pg_bin) / (name + (".exe" if os.name == "nt" else ""))
        return str(exe)
    found = shutil.which(name)
    if not found:
        raise SystemExit(f"{name} not found; pass --pg-bin with the PostgreSQL bin folder")
    return found


def _run(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{Path(cmd[0]).name} failed: {proc.stderr.strip()}")
    return proc.stdout


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def table_counts(url: str) -> dict[str, int]:
    import psycopg

    counts: dict[str, int] = {}
    with psycopg.connect(_libpq_url(url)) as conn:
        for table in COUNTED_TABLES:
            exists = conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone()[0]
            if exists:
                counts[table] = conn.execute(f'SELECT count(*) FROM public."{table}"').fetchone()[0]
    return counts


def copy_photos(storage: Path, dest: Path) -> dict[str, dict]:
    """Copy new or changed files; return {relative path: {sha256, size}} for every file."""
    manifest: dict[str, dict] = {}
    photo_root = dest / "photos"
    for folder in PHOTO_FOLDERS:
        src_root = storage / folder
        if not src_root.exists():
            continue
        for src in sorted(p for p in src_root.rglob("*") if p.is_file()):
            rel = src.relative_to(storage).as_posix()
            target = photo_root / rel
            size = src.stat().st_size
            if not target.exists() or target.stat().st_size != size:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
            digest = sha256_file(src)
            if sha256_file(target) != digest:
                shutil.copy2(src, target)
                if sha256_file(target) != digest:
                    raise RuntimeError(f"Copy of {rel} doesn't match the original")
            manifest[rel] = {"sha256": digest, "size": size}
    return manifest


def prune_dumps(db_dir: Path, keep_days: int) -> list[Path]:
    dumps = sorted(db_dir.glob("crms_*.dump"))
    cutoff = datetime.now() - timedelta(days=keep_days)
    removable = dumps[:-MIN_DUMPS_KEPT] if len(dumps) > MIN_DUMPS_KEPT else []
    removed = []
    for dump in removable:
        if datetime.fromtimestamp(dump.stat().st_mtime) < cutoff:
            dump.unlink()
            dump.with_suffix(".json").unlink(missing_ok=True)
            removed.append(dump)
    return removed


def cmd_backup(args: argparse.Namespace) -> None:
    dest = Path(args.dest)
    db_dir = dest / "db"
    db_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dump = db_dir / f"crms_{stamp}.dump"

    counts = table_counts(args.database_url)
    _run([_tool(args.pg_bin, "pg_dump"), "--format=custom", f"--file={dump}", _libpq_url(args.database_url)])
    manifest = copy_photos(Path(args.storage), dest) if args.storage else {}

    info = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "dump": dump.name,
        "dump_sha256": sha256_file(dump),
        "table_counts": counts,
        "photos": manifest,
    }
    dump.with_suffix(".json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    removed = prune_dumps(db_dir, args.keep_days)
    print(f"Backup OK: {dump.name}, {len(manifest)} photo files, rows {counts}")
    if removed:
        print(f"Removed {len(removed)} old dump(s)")


def latest_backup(dest: Path) -> tuple[Path, dict]:
    infos = sorted((dest / "db").glob("crms_*.json"))
    if not infos:
        raise RuntimeError(f"No backups found in {dest}")
    info_path = infos[-1]
    return info_path.with_suffix(".dump"), json.loads(info_path.read_text(encoding="utf-8"))


def check_photos(dest: Path, info: dict) -> list[str]:
    problems = []
    for rel, meta in info["photos"].items():
        copy = dest / "photos" / rel
        if not copy.exists():
            problems.append(f"missing photo copy: {rel}")
        elif sha256_file(copy) != meta["sha256"]:
            problems.append(f"photo copy changed or damaged: {rel}")
    return problems


def check_dump(dump: Path, info: dict, pg_bin: Optional[str]) -> list[str]:
    if not dump.exists():
        return [f"missing dump: {dump.name}"]
    if sha256_file(dump) != info["dump_sha256"]:
        return [f"dump changed or damaged: {dump.name}"]
    try:
        _run([_tool(pg_bin, "pg_restore"), "--list", str(dump)])
    except RuntimeError as exc:
        return [str(exc)]
    return []


def cmd_verify(args: argparse.Namespace) -> None:
    dest = Path(args.dest)
    dump, info = latest_backup(dest)
    problems = check_dump(dump, info, args.pg_bin) + check_photos(dest, info)
    if problems:
        raise RuntimeError("Verify FAILED:\n  " + "\n  ".join(problems))
    print(f"Verify OK: {dump.name} and {len(info['photos'])} photo files")


def _with_db(url: str, dbname: str) -> str:
    parts = urlsplit(_libpq_url(url))
    return urlunsplit(parts._replace(path="/" + dbname))


def cmd_restore_drill(args: argparse.Namespace) -> None:
    import psycopg

    dest = Path(args.dest)
    dump, info = latest_backup(dest)
    problems = check_dump(dump, info, args.pg_bin)
    if problems:
        raise RuntimeError("Restore drill FAILED:\n  " + "\n  ".join(problems))

    scratch = f"crms_restore_drill_{datetime.now().strftime('%Y%m%d%H%M%S')}"
    admin_url = _libpq_url(args.scratch_url)
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{scratch}"')
    try:
        target = _with_db(admin_url, scratch)
        _run([_tool(args.pg_bin, "pg_restore"), "--no-owner", "--exit-on-error", f"--dbname={target}", str(dump)])
        restored = table_counts(target)
        expected = info["table_counts"]
        if restored != expected:
            problems.append(f"row counts differ: backup {expected}, restored {restored}")
        problems += check_photos(dest, info)
    finally:
        if not args.keep_scratch:
            with psycopg.connect(admin_url, autocommit=True) as conn:
                conn.execute(f'DROP DATABASE IF EXISTS "{scratch}"')

    if problems:
        raise RuntimeError("Restore drill FAILED:\n  " + "\n  ".join(problems))
    print(f"Restore drill OK: {dump.name} restored, rows match {expected}, {len(info['photos'])} photos checked")


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--pg-bin", help="Folder with pg_dump and pg_restore, if they aren't on PATH")
    sub = p.add_subparsers(dest="command", required=True)

    b = sub.add_parser("backup")
    b.add_argument("--dest", required=True, help="Backup folder, ideally on an external drive")
    b.add_argument("--storage", default=os.environ.get("CRMS_STORAGE_ROOT", r"C:\CRMS_Data"))
    b.add_argument("--database-url", default=os.environ.get("CRMS_BACKUP_DATABASE_URL"))
    b.add_argument("--keep-days", type=int, default=30)

    v = sub.add_parser("verify")
    v.add_argument("--dest", required=True)

    r = sub.add_parser("restore-drill")
    r.add_argument("--dest", required=True)
    r.add_argument("--scratch-url", required=True, help="Owner connection to the server, e.g. .../postgres")
    r.add_argument("--keep-scratch", action="store_true", help="Leave the restored database for inspection")

    args = p.parse_args(argv)
    if args.command == "backup" and not args.database_url:
        p.error("set CRMS_BACKUP_DATABASE_URL or pass --database-url")
    try:
        {"backup": cmd_backup, "verify": cmd_verify, "restore-drill": cmd_restore_drill}[args.command](args)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
