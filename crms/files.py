"""Safe file names and paths, atomic copies, previews."""

import hashlib
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Optional

from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError

from crms.config import PREVIEW_CACHE_DIR


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _flush_to_disk(path: Path) -> None:
    with path.open("rb+") as f:
        f.flush()
        os.fsync(f.fileno())


def atomic_copy(src: Path, dest: Path, expected_sha256: Optional[str] = None) -> None:
    """Copy src to dest so dest is either absent or complete (audit T1-10).

    The data goes to a temporary file next to dest, is flushed to disk and checked
    against expected_sha256 (when known), and only then renamed into place.
    """
    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copyfile(src, tmp)
        _flush_to_disk(tmp)
        if expected_sha256 and sha256_of(tmp) != expected_sha256:
            raise HTTPException(status_code=409, detail=f"Stored file doesn't match its recorded hash: {src.name}")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)

_SAFE_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)}


def safe_component(value: str, what: str) -> str:
    """Return value if it is safe to use as one file or folder name, else refuse.

    Only letters, digits, '_' and '-' are allowed, so no separators, no '..',
    no drive letters and nothing Windows treats specially.
    """
    if (
        not isinstance(value, str)
        or not _SAFE_COMPONENT.fullmatch(value)
        or value.upper() in _WINDOWS_RESERVED
    ):
        raise HTTPException(status_code=422, detail=f"Unsafe {what} for a file name")
    return value


def path_inside(base: Path, *parts: str) -> Path:
    """Join parts onto base and refuse any result that escapes base."""
    target = base.joinpath(*parts).resolve()
    if not target.is_relative_to(base.resolve()):
        raise HTTPException(status_code=422, detail="Refusing a path outside the storage folder")
    return target

def build_preview(source_path: Path, doc_id: str, size: int) -> Path:
    cache_file = PREVIEW_CACHE_DIR / f"{doc_id}_{size}.jpg"
    if cache_file.exists():
        return cache_file
    if source_path.suffix.lower() == ".pdf":
        raise HTTPException(status_code=422, detail="PDF preview requires PDF renderer; use full download")
    # Written under a temporary name and renamed, so a crash or two requests at once
    # never leave a half-written preview that would then be served from the cache.
    tmp = cache_file.with_name(f".{cache_file.name}.{uuid.uuid4().hex}.tmp")
    try:
        with Image.open(source_path) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail((size, size))
            rgb.save(tmp, format="JPEG", quality=85)
        os.replace(tmp, cache_file)
    except UnidentifiedImageError as err:
        raise HTTPException(status_code=422, detail="File is not a readable image") from err
    finally:
        tmp.unlink(missing_ok=True)
    return cache_file
