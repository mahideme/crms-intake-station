"""Intake draft file and upload of confirmed pairs (audit T1-6). No Qt here, so it can be tested."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Callable, Optional


@dataclass
class IntakeItem:
    item_id: str
    source_path: str
    filename: str
    ext: str
    size_bytes: int
    modified_at: str
    sha256: str = ""
    thumb_path: str = ""
    category: str = "Unclassified"
    status: str = "ready"  # ready | duplicate | failed
    reason: str = ""
    selected_for_sync: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class PairedChildRecord:
    pair_id: str
    area_prefix: str
    child_number: str = ""
    code_item_id: Optional[str] = None
    portrait_item_id: Optional[str] = None
    confirmed: bool = False
    suggested: bool = False
    child_name: str = ""
    uploaded: bool = False

    @property
    def child_id(self) -> str:
        digits = re.sub(r"\D", "", self.child_number)
        if not digits:
            return ""
        return f"{self.area_prefix}{digits}"


# Which API document type each pair slot is uploaded as.
SLOT_DOC_TYPES = (("code_item_id", "photo_verification"), ("portrait_item_id", "child_photo"))


def save_draft(path: Path, active_batch_id: Optional[str], items: list, failed: list, pairs: list) -> None:
    """Write the intake state atomically, so a crash never leaves a half-written draft."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "version": 1,
        "active_batch_id": active_batch_id,
        "items": [asdict(i) for i in items],
        "failed": [asdict(i) for i in failed],
        "pairs": [asdict(p) for p in pairs],
    }
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def load_draft(path: Path, item_cls: type, pair_cls: type) -> Optional[dict[str, Any]]:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))

    def build(cls, rows):  # ignore keys from other versions instead of failing to start
        names = {f.name for f in fields(cls)}
        return [cls(**{k: v for k, v in row.items() if k in names}) for row in rows]

    return {
        "active_batch_id": data.get("active_batch_id"),
        "items": build(item_cls, data.get("items", [])),
        "failed": build(item_cls, data.get("failed", [])),
        "pairs": build(pair_cls, data.get("pairs", [])),
    }


def upload_key(batch_id: str, file_id: str, doc_type: str) -> str:
    """Same file, batch and type give the same key; 64 characters, so it fits the server's 100."""
    return hashlib.sha256(f"{batch_id}:{file_id}:{doc_type}".encode()).hexdigest()


def upload_pairs(
    client, batch_id: str, pairs: list, items_by_id: dict, progress: Callable[[str], None] = lambda _: None
) -> tuple[int, list[str]]:
    """Upload and confirm every confirmed, not yet uploaded pair. Returns (pairs uploaded, problems).

    Each file is uploaded under a name starting with the Child ID, so the server links it to that
    child, and with an idempotency key, so a retry after a dropped connection makes no duplicate.
    """
    done, problems = 0, []
    for rec in pairs:
        if not rec.confirmed or rec.uploaded:
            continue
        try:
            for slot, doc_type in SLOT_DOC_TYPES:
                item = items_by_id.get(getattr(rec, slot))
                if item is None:
                    raise ValueError(f"{slot} file is missing from the draft")
                progress(f"Uploading {rec.child_id} {doc_type}...")
                resp = client.upload_document(
                    batch_id,
                    item.source_path,
                    doc_type,
                    # The child ID is part of the key: two children's identical files are two uploads.
                    idempotency_key=upload_key(batch_id, f"{rec.child_id}:{item.sha256 or item.item_id}", doc_type),
                    filename=item.filename if item.filename.upper().startswith(f"{rec.child_id}_")
                    else f"{rec.child_id}_{item.filename}",
                )
                if resp.get("match_status") == "unmatched" or not resp.get("doc_id"):
                    raise ValueError("the server couldn't link the file to this Child ID")
                if resp.get("match_status") != "confirmed":
                    client.confirm_document(resp["doc_id"], rec.child_id)
            rec.uploaded = True
            done += 1
        except Exception as exc:  # noqa: BLE001 - one bad pair must not stop the rest
            from crms_desktop.messages import friendly_error

            problems.append(f"{rec.child_id}: {friendly_error(exc)[0].splitlines()[0]}")
    return done, problems
