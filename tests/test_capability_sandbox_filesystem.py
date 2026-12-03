from __future__ import annotations

from typing import Literal

import pytest

from omniagent.capability_sandbox.filesystem import (
    CapabilityFilesystem,
    FilesystemDeniedError,
    UnsafePathError,
)
from omniagent.capability_sandbox.policy import (
    Capability,
    CapabilityKind,
    Policy,
    PolicyRule,
)


def _policy(
    *, effect: Literal["allow", "deny"] = "allow", resource: str = "workspace/**"
) -> Policy:
    return Policy(
        (
            PolicyRule(
                id="filesystem-scope",
                effect=effect,
                capability=Capability(
                    kind=CapabilityKind.FILESYSTEM,
                    resource=resource,
                    operations=("*",),
                ),
                reason=f"{effect} filesystem scope",
            ),
        )
    )


def test_filesystem_allows_scoped_read_write_and_records_decisions(tmp_path) -> None:
    (tmp_path / "input.txt").write_text("source", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    decisions = []
    with CapabilityFilesystem(
        tmp_path,
        _policy(),
        invocation_id="run-1",
        on_decision=decisions.append,
    ) as filesystem:
        assert filesystem.read_text("input.txt") == "source"
        assert filesystem.write_text("nested/output.txt", "created") == len(b"created")
        assert filesystem.read_text("nested/output.txt") == "created"
        assert filesystem.list_dir("nested") == ("output.txt",)
        assert filesystem.stat("nested/output.txt").st_size == len(b"created")

    assert len(decisions) == 5
    assert all(decision.allowed for decision in decisions)
    assert all(decision.request.invocation_id == "run-1" for decision in decisions)
    assert decisions[0].request.resource == "workspace/input.txt"


def test_filesystem_denial_contains_decision_and_does_not_write(tmp_path) -> None:
    with CapabilityFilesystem(tmp_path, Policy()) as filesystem:
        with pytest.raises(FilesystemDeniedError) as caught:
            filesystem.write_text("secret.txt", "must not be written")

    assert not caught.value.decision.allowed
    assert caught.value.decision.request.action == "write"
    assert not (tmp_path / "secret.txt").exists()


@pytest.mark.parametrize(
    "path",
    ["../outside.txt", "safe/../../outside.txt", "/tmp/outside.txt", "safe\\outside.txt"],
)
def test_filesystem_rejects_non_relative_or_traversal_paths(tmp_path, path: str) -> None:
    with CapabilityFilesystem(tmp_path, _policy()) as filesystem:
        with pytest.raises(UnsafePathError):
            filesystem.read_bytes(path)


def test_filesystem_rejects_symlinked_parent_and_final_target(tmp_path) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside", encoding="utf-8")
    (sandbox / "escape-dir").symlink_to(outside, target_is_directory=True)
    (sandbox / "escape-file").symlink_to(outside / "secret.txt")

    with CapabilityFilesystem(sandbox, _policy()) as filesystem:
        with pytest.raises(UnsafePathError):
            filesystem.read_text("escape-dir/secret.txt")
        with pytest.raises(UnsafePathError):
            filesystem.read_text("escape-file")
        with pytest.raises(UnsafePathError):
            filesystem.write_text("escape-file", "overwrite")

    assert (outside / "secret.txt").read_text(encoding="utf-8") == "outside"
