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
