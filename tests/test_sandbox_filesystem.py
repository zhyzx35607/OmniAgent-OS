import pytest

from omniagent.sandbox_filesystem import (
    Capability,
    FilesystemBroker,
    FilesystemError,
    Operation,
    RunGrant,
)


def broker_for(root, operations=None):
    return FilesystemBroker([RunGrant("run-1", (Capability(
        root, operations or frozenset(Operation)),))])


def test_capabilities_traversal_symlinks_and_bounded_reads(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"secret")
    (root / "link").symlink_to(outside)
    (root / "data").write_bytes(b"12345")
    broker = broker_for(root, {Operation.READ})

    assert broker.read("run-1", "data", max_bytes=5) == b"12345"
    for path in ("../outside", "link"):
        with pytest.raises(FilesystemError):
            broker.read("run-1", path)
    with pytest.raises(FilesystemError, match="capability_denied"):
        broker.stage_write("run-1", "new")
    with pytest.raises(FilesystemError, match="read_limit_exceeded"):
        broker.read("run-1", "data", max_bytes=4)
    assert outside.read_bytes() == b"secret"
    assert all(event.byte_count >= 0 for event in broker.events)


def test_staged_create_replace_abort_and_delete_are_atomic(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    broker = broker_for(root)

    with broker.stage_write("run-1", "new") as staged:
        staged.write(b"created")
        staged.commit()
    assert (root / "new").read_bytes() == b"created"

    with pytest.raises(FilesystemError, match="commit_failed"):
        with broker.stage_write("run-1", "new") as staged:
            staged.write(b"duplicate")
            staged.commit()
    assert (root / "new").read_bytes() == b"created"

    with broker.stage_write("run-1", "new", replace=True) as staged:
        staged.write(b"replacement")
        staged.commit()
    with broker.stage_write("run-1", "discard") as staged:
        staged.write(b"never visible")
    assert not (root / "discard").exists()
    broker.delete("run-1", "new")
    assert not (root / "new").exists()
    assert any(event.denial_reason == "aborted" for event in broker.events)
