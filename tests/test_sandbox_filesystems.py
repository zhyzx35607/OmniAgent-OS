import json
import threading

import pytest

from omniagent.sandbox_filesystems import FilesystemView, MountPolicy, ReadOnlyMount
from omniagent.sandbox_filesystems.core import cleanup_abandoned, run_scenario


def test_mount_rejects_traversal_and_symlink_and_preserves_input(tmp_path):
    source = tmp_path / "inputs"
    source.mkdir()
    (source / "data").write_text("original")
    outside = tmp_path / "secret"
    outside.write_text("secret")
    (source / "escape").symlink_to(outside)
    view = FilesystemView(MountPolicy((ReadOnlyMount("input", source),), tmp_path / "scratch"),
                          "r", "tool")
    for name in ("input/../secret", "input/escape"):
        with pytest.raises(PermissionError):
            view.read_bytes(name)
    with pytest.raises(PermissionError):
        view.write_bytes("input/data", b"tamper")
    assert (source / "data").read_text() == "original"
    assert [event["decision"] for event in view.events] == ["deny", "deny", "deny"]


def test_quotas_and_run_isolation(tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    policy = MountPolicy((ReadOnlyMount("i", source),), tmp_path / "scratch", 1, 4)
    first = FilesystemView(policy, "one", "writer")
    second = FilesystemView(policy, "two", "writer")
    first.write_bytes("a", b"1234")
    with pytest.raises(PermissionError, match="quota"):
        first.write_bytes("b", b"x")
    second.write_bytes("b", b"ok")
    assert (tmp_path / "scratch/one/a").read_bytes() == b"1234"
    assert (tmp_path / "scratch/two/b").read_bytes() == b"ok"


def test_run_and_overlay_paths_cannot_escape_scratch_root(tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    policy = MountPolicy((ReadOnlyMount("i", source),), tmp_path / "scratch")
    for run_id in ("../outside", str(tmp_path / "outside")):
        with pytest.raises(ValueError, match="run_id"):
            FilesystemView(policy, run_id, "tool")

    view = FilesystemView(policy, "safe", "tool")
    outside = tmp_path / "outside"
    outside.mkdir()
    (view._root / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PermissionError, match="escape"):
        view.write_bytes("link/payload", b"blocked")
    assert not (outside / "payload").exists()


def test_concurrent_runs_and_abandoned_cleanup(tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    policy = MountPolicy((ReadOnlyMount("i", source),), tmp_path / "scratch")
    errors = []

    def write(run):
        try:
            FilesystemView(policy, run, "tool").write_bytes("x", run.encode())
        except Exception as exc:  # pragma: no cover - assertion reports unexpected races
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(run,)) for run in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert (tmp_path / "scratch/a/x").read_bytes() == b"a"
    assert (tmp_path / "scratch/b/x").read_bytes() == b"b"
    assert cleanup_abandoned(policy, {"a"}) == 1


def test_scenario_output_is_deterministic_and_reports_commit(tmp_path):
    source = tmp_path / "inputs"
    source.mkdir()
    (source / "seed.txt").write_text("seed")
    scratch = tmp_path / "scratch"
    first = run_scenario(source, scratch)
    assert run_scenario(source, scratch) == first
    report = json.loads(first)
    assert report["original_unchanged"] is True
    assert report["committed_files"] == ["result.txt"]
