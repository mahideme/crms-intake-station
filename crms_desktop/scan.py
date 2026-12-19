"""Folder scanning for intake: file types, duplicate check, thumbnails. Runs in a background worker."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from intake_sync import IntakeItem

SUPPORTED_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp", ".pdf"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}
CATEGORIES = [
    "Unclassified",
    "Child Photos",
    "Application Forms",
    "Account Books",
    "Education Information",
]


def _stem_key(filename: str) -> str:
    stem = Path(filename).stem.lower()
    cleaned = re.sub(r"(?:^|[_-])(code|portrait|photo|img|scan|front|back)(?:$|[_-])", "_", stem)
    cleaned = re.sub(r"[^a-z0-9]+", "_", cleaned).strip("_")
    return cleaned


def _scan_and_prepare_folder(
    folder_path: str,
    cache_dir: str,
) -> tuple[list[IntakeItem], list[IntakeItem]]:
    """Background worker task: scan files, hash, check readability, build cached thumbnails."""
    root = Path(folder_path)
    thumb_root = Path(cache_dir)
    thumb_root.mkdir(parents=True, exist_ok=True)

    seen_hashes: set[str] = set()
    ready_items: list[IntakeItem] = []
    failed_items: list[IntakeItem] = []

    all_files = [
        p for p in sorted(root.rglob("*"))
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS
    ]

    for p in all_files:
        try:
            st = p.stat()
        except OSError as exc:
            failed_items.append(
                IntakeItem(
                    item_id=str(uuid.uuid4()),
                    source_path=str(p),
                    filename=p.name,
                    ext=p.suffix.lower(),
                    size_bytes=0,
                    modified_at="",
                    status="failed",
                    reason=f"Unreadable file metadata: {exc}",
                )
            )
            continue

        mod_iso = datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")

        if st.st_size == 0:
            failed_items.append(
                IntakeItem(
                    item_id=str(uuid.uuid4()),
                    source_path=str(p),
                    filename=p.name,
                    ext=p.suffix.lower(),
                    size_bytes=0,
                    modified_at=mod_iso,
                    status="failed",
                    reason="Zero-byte / empty file",
                )
            )
            continue

        h = hashlib.sha256()
        try:
            with p.open("rb") as fh:
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    h.update(chunk)
        except OSError as exc:
            failed_items.append(
                IntakeItem(
                    item_id=str(uuid.uuid4()),
                    source_path=str(p),
                    filename=p.name,
                    ext=p.suffix.lower(),
                    size_bytes=st.st_size,
                    modified_at=mod_iso,
                    status="failed",
                    reason=f"Read error while hashing: {exc}",
                )
            )
            continue

        digest = h.hexdigest()
        thumb_file = thumb_root / f"{digest[:24]}.jpg"
        thumb_str = ""
        meta: dict[str, Any] = {}

        if p.suffix.lower() in IMAGE_EXTS:
            img = QImage(str(p))  # QPixmap is GUI-thread only; this runs in a worker (audit T2-1)
            if img.isNull():
                failed_items.append(
                    IntakeItem(
                        item_id=str(uuid.uuid4()),
                        source_path=str(p),
                        filename=p.name,
                        ext=p.suffix.lower(),
                        size_bytes=st.st_size,
                        modified_at=mod_iso,
                        sha256=digest,
                        status="failed",
                        reason="Corrupt or unsupported image pixels",
                    )
                )
                continue
            meta["width"] = img.width()
            meta["height"] = img.height()
            if not thumb_file.exists():
                scaled = img.scaled(160, 160, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                scaled.save(str(thumb_file), "JPG", quality=82)
            thumb_str = str(thumb_file)

        status = "duplicate" if digest in seen_hashes else "ready"
        reason = "Duplicate content hash in imported folder" if status == "duplicate" else ""
        seen_hashes.add(digest)

        ready_items.append(
            IntakeItem(
                item_id=str(uuid.uuid4()),
                source_path=str(p),
                filename=p.name,
                ext=p.suffix.lower(),
                size_bytes=st.st_size,
                modified_at=mod_iso,
                sha256=digest,
                thumb_path=thumb_str,
                category="Unclassified",
                status=status,
                reason=reason,
                meta=meta,
            )
        )

    return ready_items, failed_items

