"""Descriptor-relative filesystem broker with explicit per-run capabilities."""

from __future__ import annotations

import os
import secrets
import stat
import threading
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class Operation(StrEnum):
    READ = "read"
    CREATE = "create"
    REPLACE = "replace"
    DELETE = "delete"


class FilesystemError(Exception):
    """A filesystem operation was denied or could not be safely completed."""


@dataclass(frozen=True)
class Capability:
    """Permitted operations beneath one absolute directory root."""

    root: Path
    operations: frozenset[Operation]

    def __init__(self, root: str | Path, operations: frozenset[Operation] | set[Operation]):
        path = Path(root)
        if not path.is_absolute() or not operations:
            raise ValueError("capability needs an absolute root and at least one operation")
        normalized = frozenset(Operation(operation) for operation in operations)
        object.__setattr__(self, "root", path)
        object.__setattr__(self, "operations", normalized)


@dataclass(frozen=True)
class RunGrant:
    run_id: str
    capabilities: tuple[Capability, ...]

    def __post_init__(self) -> None:
        if not self.run_id or len(self.run_id) > 128 or "\x00" in self.run_id:
            raise ValueError("run_id must contain 1..128 characters")


@dataclass(frozen=True)
class AuditEvent:
    run_id: str
    relative_path: str
    operation: Operation
    byte_count: int
    denial_reason: str | None


def _relative_path(value: str | Path) -> tuple[str, ...]:
    raw = os.fspath(value)
    if not raw or os.path.isabs(raw) or "\x00" in raw:
        raise FilesystemError("invalid_path")
    parts = tuple(raw.split("/"))
    if any(part in {"", ".", ".."} for part in parts):
        raise FilesystemError("path_traversal")
    return parts


def _directory_flags() -> int:
    return os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)


def _open_root(path: Path) -> int:
    """Open an absolute directory one component at a time without following links."""
    flags = _directory_flags() | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            raise FilesystemError("unsupported_file_type")
        return fd
    except BaseException:
        os.close(fd)
        raise


class FilesystemBroker:
    """Run-scoped filesystem broker using directory descriptors and no-follow opens."""

    def __init__(self, grants: tuple[RunGrant, ...] | list[RunGrant]):
        self._grants = {grant.run_id: grant for grant in grants}
        if len(self._grants) != len(grants):
            raise ValueError("run identities must be unique")
        self._events: list[AuditEvent] = []
        self._lock = threading.Lock()

    @property
    def events(self) -> tuple[AuditEvent, ...]:
        with self._lock:
            return tuple(self._events)

    def _audit(self, run_id: str, path: str, operation: Operation, count: int,
               denial: str | None) -> None:
        try:
            normalized = "/".join(_relative_path(path))
        except (FilesystemError, TypeError, ValueError):
            normalized = "<invalid>"
        with self._lock:
            self._events.append(AuditEvent(run_id, normalized, operation, count, denial))

    def _root_fd(self, run_id: str, rel: str, operation: Operation) -> tuple[int, tuple[str, ...]]:
        parts = _relative_path(rel)
        grant = self._grants.get(run_id)
        if grant is None:
            raise FilesystemError("unknown_run")
        for capability in grant.capabilities:
            if operation not in capability.operations:
                continue
            try:
                fd = _open_root(capability.root)
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    os.close(fd)
                    continue
                return fd, parts
            except (OSError, RuntimeError):
                continue
        raise FilesystemError("capability_denied")

    @staticmethod
    def _parent(root_fd: int, parts: tuple[str, ...]) -> tuple[int, str]:
        fd = root_fd
        try:
            for part in parts[:-1]:
                child = os.open(part, _directory_flags() | getattr(os, "O_NOFOLLOW", 0),
                                dir_fd=fd)
                if fd != root_fd:
                    os.close(fd)
                fd = child
            return fd, parts[-1]
        except OSError as exc:
            if fd != root_fd:
                os.close(fd)
            raise FilesystemError("symlink_or_missing_parent") from exc

    def read(self, run_id: str, path: str, *, max_bytes: int = 1_048_576) -> bytes:
        if max_bytes < 0:
            raise ValueError("max_bytes must be nonnegative")
        count = 0
        succeeded = False
        denial = "denied"
        try:
            root, parts = self._root_fd(run_id, path, Operation.READ)
            try:
                parent, name = self._parent(root, parts)
                try:
                    fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                                 dir_fd=parent)
                    try:
                        if not stat.S_ISREG(os.fstat(fd).st_mode):
                            raise FilesystemError("unsupported_file_type")
                        with os.fdopen(fd, "rb", closefd=False) as stream:
                            data = stream.read(max_bytes + 1)
                        if len(data) > max_bytes:
                            raise FilesystemError("read_limit_exceeded")
                        count = len(data)
                        succeeded = True
                        denial = None
                        return data
                    finally:
                        os.close(fd)
                finally:
                    if parent != root:
                        os.close(parent)
            except BaseException:
                os.close(root)
                raise
            os.close(root)
        except (OSError, FilesystemError) as exc:
            reason = str(exc) if isinstance(exc, FilesystemError) else "filesystem_error"
            denial = reason
            raise FilesystemError(reason) from exc
        finally:
            self._audit(run_id, path, Operation.READ, count, None if succeeded else denial)

    def stage_write(self, run_id: str, path: str, *, replace: bool = False) -> StagedWrite:
        operation = Operation.REPLACE if replace else Operation.CREATE
        try:
            root, parts = self._root_fd(run_id, path, operation)
            parent, name = self._parent(root, parts)
            temp_name = ".omniagent-stage-" + secrets.token_hex(12)
            fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                         getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=parent)
            return StagedWrite(self, run_id, path, operation, parent, root, name,
                               temp_name, fd)
        except (OSError, FilesystemError) as exc:
            if "root" in locals():
                if "parent" in locals() and parent != root:
                    os.close(parent)
                os.close(root)
            reason = str(exc) if isinstance(exc, FilesystemError) else "filesystem_error"
            self._audit(run_id, path, operation, 0, reason)
            raise FilesystemError(reason) from exc

    def delete(self, run_id: str, path: str) -> None:
        count = 0
        try:
            root, parts = self._root_fd(run_id, path, Operation.DELETE)
            parent, name = self._parent(root, parts)
            try:
                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    raise FilesystemError("unsupported_file_type")
                count = info.st_size
                os.unlink(name, dir_fd=parent)
            finally:
                if parent != root:
                    os.close(parent)
                os.close(root)
        except (OSError, FilesystemError) as exc:
            reason = str(exc) if isinstance(exc, FilesystemError) else "filesystem_error"
            self._audit(run_id, path, Operation.DELETE, count, reason)
            raise FilesystemError(reason) from exc
        self._audit(run_id, path, Operation.DELETE, count, None)


class StagedWrite:
    """A same-directory staged write that commits atomically or aborts on close."""

    def __init__(self, broker: FilesystemBroker, run_id: str, path: str, operation: Operation,
                 parent_fd: int, root_fd: int, target: str, temp: str, fd: int):
        self._broker, self._run_id, self._path, self._operation = broker, run_id, path, operation
        self._parent_fd, self._root_fd = parent_fd, root_fd
        self._target, self._temp, self._fd = target, temp, fd
        self._count = 0
        self._finished = False

    def write(self, data: bytes) -> int:
        if self._finished:
            raise ValueError("staged write is already finished")
        view = memoryview(data)
        while view:
            written = os.write(self._fd, view)
            self._count += written
            view = view[written:]
        return len(data)

    def commit(self) -> None:
        if self._finished:
            raise ValueError("staged write is already finished")
        try:
            os.fsync(self._fd)
            os.close(self._fd)
            if self._operation is Operation.CREATE:
                os.link(self._temp, self._target, src_dir_fd=self._parent_fd,
                        dst_dir_fd=self._parent_fd, follow_symlinks=False)
                os.unlink(self._temp, dir_fd=self._parent_fd)
            else:
                try:
                    info = os.stat(self._target, dir_fd=self._parent_fd, follow_symlinks=False)
                except FileNotFoundError as exc:
                    raise FilesystemError("target_missing") from exc
                if not stat.S_ISREG(info.st_mode):
                    raise FilesystemError("unsupported_file_type")
                os.replace(self._temp, self._target, src_dir_fd=self._parent_fd,
                           dst_dir_fd=self._parent_fd)
            os.fsync(self._parent_fd)
            self._finished = True
            self._broker._audit(self._run_id, self._path, self._operation, self._count, None)
            self._close_descriptors()
        except (OSError, FilesystemError) as exc:
            self.abort()
            reason = str(exc) if isinstance(exc, FilesystemError) else "commit_failed"
            self._broker._audit(self._run_id, self._path, self._operation, self._count, reason)
            raise FilesystemError(reason) from exc

    def abort(self) -> None:
        if self._finished:
            return
        try:
            os.close(self._fd)
        except OSError:
            pass
        try:
            os.unlink(self._temp, dir_fd=self._parent_fd)
        except FileNotFoundError:
            pass
        self._finished = True
        self._broker._audit(self._run_id, self._path, self._operation, self._count, "aborted")
        self._close_descriptors()

    def _close_descriptors(self) -> None:
        if self._parent_fd != self._root_fd:
            os.close(self._parent_fd)
        os.close(self._root_fd)

    def __enter__(self) -> StagedWrite:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if not self._finished:
            self.abort()
