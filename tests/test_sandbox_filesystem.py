import json

import pytest

from omniagent.sandbox_filesystem import CopyOnWriteFilesystem, FilesystemError, Quotas, replay


def test_overlay_commit_discard_quotas_and_usage_accounting(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "existing").write_bytes(b"old")
    fs = CopyOnWriteFilesystem(root, Quotas(max_bytes=5, max_files=2, max_operations=10))
    fs.write("existing", b"x")
    fs.write("new", b"1234")
    assert fs.usage.bytes == 5
    assert fs.usage.files == 2
    fs.delete("existing")
    assert fs.usage.bytes == 4
    assert fs.usage.files == 1
    fs.write("new", b"12")
    assert fs.usage.bytes == 2
    assert (root / "existing").read_bytes() == b"old"
    fs.commit()
    assert not (root / "existing").exists()
    assert (root / "new").read_bytes() == b"12"

    discard = CopyOnWriteFilesystem(root)
    discard.write("new", b"discard")
    discard.discard()
    assert (root / "new").read_bytes() == b"12"


def test_paths_symlinks_directory_operations_and_typed_quotas(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)
    fs = CopyOnWriteFilesystem(root, Quotas(max_bytes=2, max_files=1, max_operations=2))
    for path in ("../outside", "/absolute", "a//b", "escape/secret"):
        with pytest.raises(FilesystemError):
            fs.write(path, b"x")
    fs.mkdir("dir")
    with pytest.raises(FilesystemError, match="operation_quota_exceeded"):
        fs.write("file", b"x")

    quota = CopyOnWriteFilesystem(root, Quotas(max_bytes=1, max_files=1))
    with pytest.raises(FilesystemError, match="quota_exceeded"):
        quota.write("large", b"12")
    assert quota.usage.bytes == 0
    quota.mkdir("folder")
    quota.write("folder/file", b"x")
    assert quota.listdir("folder") == ["file"]


def test_jsonl_replay_is_deterministic_and_discard_leaves_backing_unchanged(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "seed").write_text("seed")
    operations = [
        {"op": "read", "path": "seed"},
        {"op": "write", "path": "result", "data": "done"},
        {"op": "listdir"},
    ]
    first = replay(root, operations)
    assert replay(root, operations) == first
    assert json.loads(first)["usage"] == {"bytes": 8, "files": 2, "operations": 3}
    assert not (root / "result").exists()
    discarded = replay(root, [{"op": "write", "path": "temporary", "data": "x"},
                              {"op": "discard"}])
    assert json.loads(discarded)["results"][-1]["ok"]
    assert not (root / "temporary").exists()
    replay(root, [{"op": "write", "path": "committed", "data": "yes"}, {"op": "commit"}])
    assert (root / "committed").read_text() == "yes"


def test_normalized_paths_nested_mkdir_and_empty_directory_commit(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    fs = CopyOnWriteFilesystem(root)
    fs.mkdir("./nested/leaf", parents=True)
    assert fs.listdir("nested") == ["leaf"]
    with pytest.raises(FilesystemError, match="invalid_path"):
        fs.read(".")
    fs.commit()
    assert (root / "nested/leaf").is_dir()

    second = CopyOnWriteFilesystem(root)
    second.delete("nested/leaf")
    second.commit()
    assert not (root / "nested/leaf").exists()


def test_failed_overwrite_keeps_previous_staged_data(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "base").write_bytes(b"1234")
    fs = CopyOnWriteFilesystem(root, Quotas(max_bytes=4, max_files=1))
    fs.write("base", b"ok")
    with pytest.raises(FilesystemError, match="quota_exceeded"):
        fs.write("base", b"12345")
    assert fs.read("base") == b"ok"
    assert fs.usage.bytes == 2
