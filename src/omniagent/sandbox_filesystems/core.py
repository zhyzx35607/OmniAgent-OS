"""Read-only input mounts and bounded per-run copy-on-write filesystems."""

from __future__ import annotations

import json
import os
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _safe_relative(value: str) -> Path:
    path = Path(value)
    if path.is_absolute() or not value or ".." in path.parts or "\x00" in value:
        raise ValueError("path traversal or invalid relative path")
    return path


@dataclass(frozen=True)
class ReadOnlyMount:
    name: str
    source: Path

    def __post_init__(self) -> None:
        if not self.name or "/" in self.name or ".." in self.name:
            raise ValueError("invalid mount name")
        object.__setattr__(self, "source", Path(self.source).resolve(strict=True))
        if not self.source.is_dir():
            raise ValueError("mount source must be a directory")


@dataclass(frozen=True)
class MountPolicy:
    mounts: tuple[ReadOnlyMount, ...]
    scratch_root: Path
    max_files: int = 128
    max_bytes: int = 4_194_304

    def __post_init__(self) -> None:
        if len({mount.name for mount in self.mounts}) != len(self.mounts):
            raise ValueError("mount names must be unique")
        if self.max_files < 0 or self.max_bytes < 0:
            raise ValueError("quotas must be nonnegative")
        object.__setattr__(self, "scratch_root", Path(self.scratch_root).resolve())


class FilesystemView:
    """Tool-facing view. Every run gets a private overlay and isolated quota."""

    def __init__(self, policy: MountPolicy, run_id: str, tool: str):
        if not run_id or not tool:
            raise ValueError("run_id and tool are required")
        if Path(run_id).name != run_id or run_id in {".", ".."} or "\\" in run_id:
            raise ValueError("run_id must be a single path component")
        self.policy, self.run_id, self.tool = policy, run_id, tool
        self._root = policy.scratch_root / run_id
        self._root.mkdir(parents=True, exist_ok=True)
        self._events: list[dict[str, Any]] = []
        self._lock = threading.RLock()
        self._closed = False

    @property
    def events(self) -> tuple[dict[str, Any], ...]:
        return tuple(dict(event) for event in self._events)

    def _record(self, operation: str, path: str, decision: str, reason: str) -> None:
        self._events.append({"run_id": self.run_id, "tool": self.tool,
                             "operation": operation, "path": path,
                             "decision": decision, "reason": reason})

    def _mount_path(self, value: str) -> Path:
        mount, separator, relative = value.partition("/")
        if not separator or mount not in {item.name for item in self.policy.mounts}:
            raise ValueError("unknown mount")
        relative_path = _safe_relative(relative)
        source = next(item.source for item in self.policy.mounts if item.name == mount)
        target = source.joinpath(relative_path)
        resolved = target.resolve(strict=True)
        if not resolved.is_relative_to(source):
            raise ValueError("symlink escape")
        return resolved

    def read_bytes(self, path: str) -> bytes:
        with self._lock:
            try:
                target = self._mount_path(path)
                if not target.is_file():
                    raise ValueError("not a file")
                data = target.read_bytes()
            except (OSError, ValueError, RuntimeError) as exc:
                self._record("read", path, "deny", str(exc))
                raise PermissionError(str(exc)) from exc
            self._record("read", path, "allow", "read_only_mount")
            return data

    def _overlay_path(self, path: str) -> Path:
        relative = _safe_relative(path)
        target = self._root.joinpath(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        root = self._root.resolve()
        if (not target.parent.resolve().is_relative_to(root) or
                not target.resolve().is_relative_to(root)):
            raise ValueError("scratch symlink escape")
        return target

    def write_bytes(self, path: str, data: bytes) -> None:
        with self._lock:
            try:
                if self._closed:
                    raise ValueError("run is closed")
                if path.split("/", 1)[0] in {item.name for item in self.policy.mounts}:
                    raise ValueError("read-only mount")
                target = self._overlay_path(path)
                current = {item.relative_to(self._root).as_posix(): item.stat().st_size
                           for item in self._root.rglob("*") if item.is_file() and
                           not item.name.endswith(".tmp")}
                projected = dict(current)
                projected[path] = len(data)
                exceeds_files = len(projected) > self.policy.max_files
                exceeds_bytes = sum(projected.values()) > self.policy.max_bytes
                if exceeds_files or exceeds_bytes:
                    raise ValueError("scratch quota exceeded")
                temporary = target.with_name(target.name + ".tmp")
                temporary.write_bytes(data)
                os.replace(temporary, target)
            except (OSError, ValueError) as exc:
                self._record("write", path, "deny", str(exc))
                raise PermissionError(str(exc)) from exc
            self._record("write", path, "allow", "scratch_overlay")

    def commit(self) -> None:
        with self._lock:
            self._closed = True
            self._record("commit", ".", "allow", "overlay_committed")

    def discard(self) -> None:
        with self._lock:
            shutil.rmtree(self._root, ignore_errors=True)
            self._closed = True
            self._record("discard", ".", "allow", "overlay_discarded")


def cleanup_abandoned(policy: MountPolicy, active_runs: set[str] | None = None) -> int:
    active = active_runs or set()
    removed = 0
    if policy.scratch_root.exists():
        for path in policy.scratch_root.iterdir():
            if path.is_dir() and path.name not in active:
                shutil.rmtree(path)
                removed += 1
    return removed


def run_scenario(source: Path, scratch: Path) -> str:
    policy = MountPolicy((ReadOnlyMount("input", source),), scratch, max_files=1, max_bytes=8)
    view = FilesystemView(policy, "scenario", "demo")
    original = (source / "seed.txt").read_bytes()
    view.read_bytes("input/seed.txt")
    try:
        view.write_bytes("input/seed.txt", b"denied")
    except PermissionError:
        pass
    view.write_bytes("result.txt", b"done")
    try:
        view.write_bytes("overflow.txt", b"quota")
    except PermissionError:
        pass
    committed = sorted(path.relative_to(view._root).as_posix() for path in view._root.rglob("*")
                       if path.is_file())
    view.commit()
    abandoned = FilesystemView(policy, "abandoned", "demo")
    abandoned.write_bytes("temp", b"x")
    cleaned = cleanup_abandoned(policy, {"scenario"})
    unchanged = (source / "seed.txt").read_bytes() == original
    report = {"schema_version": 1, "original_unchanged": unchanged,
              "committed_files": committed, "cleaned_runs": cleaned, "events": list(view.events)}
    return json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n"
