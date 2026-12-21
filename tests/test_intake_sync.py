"""Intake draft and upload of confirmed pairs (audit T1-6)."""

import intake_sync
from intake_sync import IntakeItem, PairedChildRecord


def _item(i):
    return IntakeItem(item_id=f"i{i}", source_path=f"/x/{i}.jpg", filename=f"{i}.jpg", ext=".jpg",
                      size_bytes=1, modified_at="", sha256=f"h{i}")


def _pair(n, confirmed=True, uploaded=False):
    return PairedChildRecord(pair_id=f"p{n}", area_prefix="ABY", child_number=f"000{n}",
                             code_item_id=f"i{2 * n}", portrait_item_id=f"i{2 * n + 1}",
                             confirmed=confirmed, uploaded=uploaded)


class FakeClient:
    def __init__(self, unmatched=()):
        self.uploads, self.confirms, self.unmatched = [], [], set(unmatched)

    def upload_document(self, batch_id, path, doc_type, idempotency_key=None, filename=None):
        self.uploads.append((filename, doc_type, idempotency_key))
        if filename.split("_")[0] in self.unmatched:
            return {"unmatched_photo_id": "u", "match_status": "unmatched"}
        return {"doc_id": f"d{len(self.uploads)}", "match_status": "suggested"}

    def confirm_document(self, doc_id, child_id=None):
        self.confirms.append((doc_id, child_id))


def test_draft_round_trip(tmp_path):
    path = tmp_path / "drafts" / "d.json"
    items, pairs = [_item(i) for i in range(4)], [_pair(1)]
    intake_sync.save_draft(path, "b1", items, [], pairs)
    d = intake_sync.load_draft(path, IntakeItem, PairedChildRecord)
    assert d["active_batch_id"] == "b1" and d["items"] == items and d["pairs"] == pairs
    assert not list(path.parent.glob("*.tmp"))


def test_upload_only_confirmed_new_pairs_and_confirms_each_doc():
    items = {f"i{i}": _item(i) for i in range(8)}
    pairs = [_pair(1), _pair(2, confirmed=False), _pair(3, uploaded=True)]
    c = FakeClient()
    done, problems = intake_sync.upload_pairs(c, "b1", pairs, items)
    assert (done, problems) == (1, [])
    assert [u[:2] for u in c.uploads] == [("ABY0001_2.jpg", "photo_verification"), ("ABY0001_3.jpg", "child_photo")]
    # stable key, so a retry cannot duplicate; hashed so it fits the server column (100 characters)
    assert c.uploads[0][2] == intake_sync.upload_key("b1", "ABY0001:h2", "photo_verification")
    assert len(c.uploads[0][2]) == 64
    assert c.confirms == [("d1", "ABY0001"), ("d2", "ABY0001")]
    assert pairs[0].uploaded and not pairs[1].uploaded
    assert intake_sync.upload_pairs(c, "b1", pairs, items) == (0, [])  # nothing uploaded twice


def test_unmatched_pair_is_reported_and_others_continue():
    items = {f"i{i}": _item(i) for i in range(8)}
    pairs = [_pair(1), _pair(2)]
    done, problems = intake_sync.upload_pairs(FakeClient(unmatched={"ABY0001"}), "b1", pairs, items)
    assert done == 1 and problems[0].startswith("ABY0001:")
    assert not pairs[0].uploaded and pairs[1].uploaded


def test_file_name_already_starting_with_child_id_is_not_prefixed_twice():
    client = FakeClient()
    items = {f"i{i}": _item(i) for i in range(4)}
    items["i2"].filename = "ABY0001_code.jpg"
    intake_sync.upload_pairs(client, "b1", [_pair(1)], items)
    assert [u[0] for u in client.uploads] == ["ABY0001_code.jpg", "ABY0001_3.jpg"]


def test_identical_files_for_two_children_are_two_uploads():
    """Same bytes for two children used to give one key: the second child's upload was a silent replay."""
    items = {f"i{i}": _item(i) for i in range(6)}
    for i in items.values():
        i.sha256 = "same"
    client = FakeClient()
    assert intake_sync.upload_pairs(client, "b1", [_pair(1), _pair(2)], items) == (2, [])
    assert len({u[2] for u in client.uploads}) == 4
