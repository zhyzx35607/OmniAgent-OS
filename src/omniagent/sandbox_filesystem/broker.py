"""Filesystem broker using root-relative descriptors and atomic staged writes."""

from __future__ import annotations

import os
import secrets
import stat
import threading
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath


class Operation(StrEnum):
    READ = "read"
    CREATE = "create"
    REPLACE = "replace"
    DELETE = "delete"


class FilesystemError(PermissionError):
    """A filesystem operation was denied or failed safely."""


@dataclass(frozen=True)
class Capability:
    root: Path
    operations: frozenset[Operation]

    def __post_init__(self) -> None:
        root = Path(self.root).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("capability root must be a directory")
        object.__setattr__(self, "root", root)
        object.__setattr__(self, "operations", frozenset(Operation(op) for op in self.operations))


@dataclass(frozen=True)
class RunGrant:
    run_id: str
    capabilities: tuple[Capability, ...]

    def __post_init__(self) -> None:
        if not self.run_id or "/" in self.run_id or "\\" in self.run_id:
            raise ValueError("invalid run identity")


@dataclass(frozen=True)
class AuditEvent:
    run_id: str
    relative_path: str
    operation: str
    byte_count: int
    denial_reason: str | None


class FilesystemBroker:
    def __init__(self, grants: list[RunGrant] | tuple[RunGrant, ...]):
        self._grants = {grant.run_id: grant for grant in grants}
        if len(self._grants) != len(grants):
            raise ValueError("run grants must be unique")
        self._events: list[AuditEvent] = []
        self._lock = threading.RLock()

    @property
    def events(self) -> tuple[AuditEvent, ...]:
        with self._lock:
            return tuple(self._events)

    def _event(self, run_id: str, path: str, op: Operation, count: int, reason: str | None) -> None:
        self._events.append(AuditEvent(run_id, path, op.value, count, reason))

    @staticmethod
    def _relative(path: str) -> tuple[str, ...]:
        if not path or "\x00" in path or "\\" in path:
            raise ValueError("invalid_path")
        parsed = PurePosixPath(path)
        if parsed.is_absolute() or any(part in {"", ".", ".."} for part in path.split("/")):
            raise ValueError("path_traversal")
        return tuple(parsed.parts)

    @staticmethod
    def _open_root(root: Path) -> int:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        return os.open(root, flags)

    @classmethod
    def _parent_fd(
        cls, root: Path, parts: tuple[str, ...], *, create: bool = False
    ) -> tuple[int, str]:
        fd = cls._open_root(root)
        try:
            for part in parts[:-1]:
                try:
                    child = os.open(part, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) |
                                    getattr(os, "O_NOFOLLOW", 0), dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    os.mkdir(part, 0o700, dir_fd=fd)
                    child = os.open(part, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) |
                                    getattr(os, "O_NOFOLLOW", 0), dir_fd=fd)
                os.close(fd)
                fd = child
            return fd, parts[-1]
        except BaseException:
            os.close(fd)
            raise

    def _authorize(
        self, run_id: str, path: str, op: Operation
    ) -> tuple[Capability, tuple[str, ...]]:
        parts = self._relative(path)
        grant = self._grants.get(run_id)
        if grant is None:
            raise ValueError("capability_denied")
        capability = next((item for item in grant.capabilities if op in item.operations), None)
        if capability is None:
            raise ValueError("capability_denied")
        return capability, parts

    def read(self, run_id: str, path: str, *, max_bytes: int = 1_048_576) -> bytes:
        op = Operation.READ
        count = 0
        try:
            if max_bytes < 0:
                raise ValueError("invalid_read_limit")
            cap, parts = self._authorize(run_id, path, op)
            parent, name = self._parent_fd(cap.root, parts)
            try:
                fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise ValueError("unsupported_file_type")
                    data = bytearray()
                    while len(data) <= max_bytes:
                        chunk = os.read(fd, min(65536, max_bytes + 1 - len(data)))
                        if not chunk:
                            break
                        data.extend(chunk)
                    if len(data) > max_bytes:
                        raise ValueError("read_limit_exceeded")
                    count = len(data)
                    result = bytes(data)
                finally:
                    os.close(fd)
            finally:
                os.close(parent)
        except (OSError, ValueError) as exc:
            reason = str(exc) or "filesystem_denied"
            with self._lock:
                self._event(run_id, path, op, count, reason)
            raise FilesystemError(reason) from exc
        else:
            with self._lock:
                self._event(run_id, path, op, count, None)
            return result

    def stage_write(self, run_id: str, path: str, *, replace: bool = False) -> StagedWrite:
        op = Operation.REPLACE if replace else Operation.CREATE
        try:
            cap, parts = self._authorize(run_id, path, op)
            parent, name = self._parent_fd(cap.root, parts, create=True)
            return StagedWrite(self, run_id, path, op, parent, name)
        except (OSError, ValueError) as exc:
            reason = str(exc) or "filesystem_denied"
            with self._lock:
                self._event(run_id, path, op, 0, reason)
            raise FilesystemError(reason) from exc

    def delete(self, run_id: str, path: str) -> None:
        op = Operation.DELETE
        try:
            cap, parts = self._authorize(run_id, path, op)
            parent, name = self._parent_fd(cap.root, parts)
            try:
                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("unsupported_file_type")
                os.unlink(name, dir_fd=parent)
            finally:
                os.close(parent)
        except (OSError, ValueError) as exc:
            reason = str(exc) or "filesystem_denied"
            with self._lock:
                self._event(run_id, path, op, 0, reason)
            raise FilesystemError(reason) from exc
        with self._lock:
            self._event(run_id, path, op, 0, None)


class StagedWrite:
    """Private temporary file committed atomically or removed on abort."""

    def __init__(self, broker: FilesystemBroker, run_id: str, path: str, operation: Operation,
                 parent_fd: int, name: str):
        self._broker, self._run_id, self._path = broker, run_id, path
        self._operation, self._parent_fd, self._name = operation, parent_fd, name
        self._temp = ".omniagent-" + secrets.token_hex(12)
        self._fd = os.open(self._temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                           getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=parent_fd)
        self._count = 0
        self._finished = False

    def write(self, data: bytes) -> None:
        if self._finished:
            raise FilesystemError("transaction_finished")
        view = memoryview(data)
        while view:
            written = os.write(self._fd, view)
            view = view[written:]
            self._count += written

    def commit(self) -> None:
        if self._finished:
            raise FilesystemError("transaction_finished")
        try:
            os.fsync(self._fd)
            os.close(self._fd)
            self._fd = -1
            if self._operation is Operation.CREATE:
                os.link(self._temp, self._name, src_dir_fd=self._parent_fd,
                        dst_dir_fd=self._parent_fd, follow_symlinks=False)
                os.unlink(self._temp, dir_fd=self._parent_fd)
            else:
                existing = os.stat(self._name, dir_fd=self._parent_fd, follow_symlinks=False)
                if not stat.S_ISREG(existing.st_mode):
                    raise ValueError("unsupported_file_type")
                os.replace(self._temp, self._name, src_dir_fd=self._parent_fd,
                           dst_dir_fd=self._parent_fd)
            self._finished = True
            with self._broker._lock:
                self._broker._event(self._run_id, self._path, self._operation, self._count, None)
        except (OSError, ValueError) as exc:
            self.abort("commit_failed")
            raise FilesystemError("commit_failed") from exc
        finally:
            if self._finished:
                try:
                    os.close(self._parent_fd)
                except OSError:
                    pass

    def abort(self, reason: str = "aborted") -> None:
        if self._finished:
            return
        self._finished = True
        if self._fd >= 0:
            os.close(self._fd)
        try:
            os.unlink(self._temp, dir_fd=self._parent_fd)
        except FileNotFoundError:
            pass
        os.close(self._parent_fd)
        with self._broker._lock:
            self._broker._event(self._run_id, self._path, self._operation, self._count, reason)

    def __enter__(self) -> StagedWrite:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if not self._finished:
            self.abort()
