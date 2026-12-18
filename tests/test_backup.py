"""Backups, verification and the restore drill (audit T0-6, OPS-01)."""

import json
import shutil

import pytest

import crms_backup
import main
from conftest import TEST_DB_URL
from factories import add_area, add_user

pytestmark = pytest.mark.skipif(
    not (shutil.which("pg_dump") and shutil.which("pg_restore")), reason="pg_dump/pg_restore not installed"
)


@pytest.fixture
def setup(fresh_db, tmp_path):
    with main.SessionLocal() as db:
        aby = add_area(db, "ABY")
        db.add(main.Child(child_id="ABY0001", area_id=aby.id, full_name="Child A"))
        add_user(db, "u-org", "organizer", "ABY")
        db.commit()
    storage = tmp_path / "CRMS_Data"
    (storage / "originals").mkdir(parents=True)
    (storage / "originals" / "a.jpg").write_bytes(b"photo-a")
    (storage / "organized" / "ABY" / "2026").mkdir(parents=True)
    (storage / "organized" / "ABY" / "2026" / "b.jpg").write_bytes(b"photo-b")
    (storage / "previews").mkdir()
    (storage / "previews" / "cache.jpg").write_bytes(b"cache")
    dest = tmp_path / "backups"
    return storage, dest


def _backup(storage, dest):
    return crms_backup.main(
        ["backup", "--dest", str(dest), "--storage", str(storage), "--database-url", TEST_DB_URL]
    )


def test_backup_then_verify(setup):
    storage, dest = setup
    assert _backup(storage, dest) == 0
    info = json.loads(next((dest / "db").glob("*.json")).read_text())
    assert info["table_counts"]["children"] == 1
    assert set(info["photos"]) == {"originals/a.jpg", "organized/ABY/2026/b.jpg"}  # previews skipped
    assert (dest / "photos" / "originals" / "a.jpg").read_bytes() == b"photo-a"
    assert crms_backup.main(["verify", "--dest", str(dest)]) == 0


def test_verify_catches_damaged_photo_and_dump(setup, capsys):
    storage, dest = setup
    _backup(storage, dest)
    (dest / "photos" / "originals" / "a.jpg").write_bytes(b"damaged")
    assert crms_backup.main(["verify", "--dest", str(dest)]) == 1
    assert "originals/a.jpg" in capsys.readouterr().err

    _backup(storage, dest)  # repairs the copy
    assert crms_backup.main(["verify", "--dest", str(dest)]) == 0
    dump = sorted((dest / "db").glob("*.dump"))[-1]
    dump.write_bytes(dump.read_bytes()[:100])
    assert crms_backup.main(["verify", "--dest", str(dest)]) == 1


def test_restore_drill_restores_and_matches(setup):
    storage, dest = setup
    _backup(storage, dest)
    assert crms_backup.main(["restore-drill", "--dest", str(dest), "--scratch-url", TEST_DB_URL]) == 0


def test_old_dumps_are_pruned_but_seven_always_kept(tmp_path):
    import os
    import time

    db_dir = tmp_path / "db"
    db_dir.mkdir()
    old = time.time() - 90 * 86400
    for i in range(10):
        d = db_dir / f"crms_2026010{i}_000000.dump"
        d.write_bytes(b"x")
        os.utime(d, (old, old))
    removed = crms_backup.prune_dumps(db_dir, keep_days=30)
    assert len(removed) == 3
    assert len(list(db_dir.glob("*.dump"))) == 7


def test_missing_photo_folder_fails_instead_of_backing_up_nothing(setup, tmp_path, capsys):
    _, dest = setup
    assert _backup(tmp_path / "no_such_folder", dest) == 1
    assert "photo storage folder not found" in capsys.readouterr().err
    empty = tmp_path / "wrong_root"
    empty.mkdir()
    assert _backup(empty, dest) == 1
    assert not (dest / "db").exists() or not list((dest / "db").glob("*.dump"))


def test_changed_original_keeps_the_old_copy(setup, capsys):
    storage, dest = setup
    assert _backup(storage, dest) == 0
    (storage / "originals" / "a.jpg").write_bytes(b"damaged-original")
    assert _backup(storage, dest) == 1
    assert "original changed since the last backup: originals/a.jpg" in capsys.readouterr().out
    kept = list((dest / "photos_previous").rglob("a.jpg"))
    assert len(kept) == 1 and kept[0].read_bytes() == b"photo-a"
    assert (dest / "photos" / "originals" / "a.jpg").read_bytes() == b"damaged-original"
    assert _backup(storage, dest) == 0  # reported once, then back to normal


def test_photos_disappearing_is_reported(setup, capsys):
    storage, dest = setup
    assert _backup(storage, dest) == 0
    shutil.rmtree(storage / "organized")
    for f in (storage / "originals").iterdir():
        f.unlink()
    assert _backup(storage, dest) == 1
    assert "has none" in capsys.readouterr().out


def test_version_check_rejects_old_pg_dump(monkeypatch):
    monkeypatch.setattr(crms_backup, "_run", lambda cmd: "pg_dump (PostgreSQL) 9.6.1\n")
    with pytest.raises(RuntimeError, match="pg_dump is version 9"):
        crms_backup._check_versions("pg_dump", TEST_DB_URL, "pg_dump", newer_ok=True)


def test_some_photos_disappearing_is_reported(setup, capsys):
    storage, dest = setup
    assert _backup(storage, dest) == 0
    (storage / "originals" / "a.jpg").unlink()
    assert _backup(storage, dest) == 1
    out = capsys.readouterr().out
    assert "photo gone from the store since the last backup: originals/a.jpg" in out
    assert (dest / "photos" / "originals" / "a.jpg").read_bytes() == b"photo-a"
