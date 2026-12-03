"""Capability-gated filesystem access rooted at an open directory descriptor.

All user paths are POSIX-style relative paths inside ``root``. Traversal and
symlinks are rejected. Parent components are opened relative to directory file
descriptors with ``O_NOFOLLOW``, so renaming the configured root or replacing a
path component cannot redirect an operation outside the opened root.
"""

from __future__ import annotations

import errno
import os
import secrets
import stat as stat_module
import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from .policy import Decision, Policy

from .policy import CapabilityKind, PolicyRequest

if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
    raise RuntimeError("capability filesystem requires O_NOFOLLOW and O_DIRECTORY support")

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_NOFOLLOW = os.O_NOFOLLOW


class FilesystemError(Exception):
    """Base class for sandbox filesystem failures."""


class UnsafePathError(FilesystemError):
    """Raised when a path is malformed or would traverse a symlink."""


class FilesystemDeniedError(FilesystemError):
    """Raised when policy denies an operation; ``decision`` is traceable."""

    def __init__(self, path: str, decision: Decision) -> None:
        self.path = path
        self.decision = decision
        super().__init__(f"filesystem {decision.reason or 'operation denied'}: {path}")


class CapabilityFilesystem:
    """Filesystem facade enforcing policy and confinement for each operation.

    ``resource_root`` is the policy-visible name of this root (``workspace`` by
    default). For example, a rule on ``workspace/**`` covers the root and its
    descendants. The physical root is opened once and later operations use
    descriptor-relative traversal. Symlinks are rejected even when they point
    back inside the root, giving callers one consistent path model.

    ``on_decision`` can attach each policy decision to an agent run trace. It is
    called before the requested filesystem operation. Policy denial raises
    :class:`FilesystemDeniedError` and leaves the filesystem untouched.
    """

    def __init__(
        self,
        root: str | os.PathLike[str],
        policy: Policy,
        *,
        invocation_id: str = "",
        resource_root: str = "workspace",
        on_decision: Callable[[Decision], None] | None = None,
    ) -> None:
        if not isinstance(invocation_id, str):
            raise TypeError("invocation_id must be a string")
        if (
            not isinstance(resource_root, str)
            or not resource_root
            or "/" in resource_root
            or resource_root in {".", ".."}
            or "\\" in resource_root
            or "\x00" in resource_root
        ):
            raise ValueError("resource_root must be one nonempty path component")
        resolved_root = Path(root).resolve(strict=True)
        if not resolved_root.is_dir():
            raise NotADirectoryError(os.fspath(resolved_root))
        self._root_fd = os.open(os.fspath(resolved_root), _DIRECTORY_FLAGS)
        self._policy = policy
        self._invocation_id = invocation_id
        self._resource_root = resource_root
        self._on_decision = on_decision
        self._fd_lock = threading.Lock()
        self._closed = False

    def close(self) -> None:
        """Close the pinned root descriptor. Safe to call more than once."""
        with self._fd_lock:
            if not self._closed:
                os.close(self._root_fd)
                self._closed = True

    def __enter__(self) -> CapabilityFilesystem:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def read_bytes(self, path: str | os.PathLike[str]) -> bytes:
        """Read a regular file after checking the ``read`` capability."""
        parts = self._parts(path)
        resource = self._resource(parts)
        self._authorize("read", resource, os.fspath(path))
        parent_fd = self._open_parent(parts)
        try:
            flags = os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
            file_fd = os.open(parts[-1], flags, dir_fd=parent_fd)
            try:
                if not stat_module.S_ISREG(os.fstat(file_fd).st_mode):
                    raise UnsafePathError(f"not a regular file: {path}")
                chunks: list[bytes] = []
                while chunk := os.read(file_fd, 1024 * 1024):
                    chunks.append(chunk)
                return b"".join(chunks)
            finally:
                os.close(file_fd)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise UnsafePathError(f"symlink path rejected: {path}") from exc
            raise
        finally:
            os.close(parent_fd)

    def read_text(
        self,
        path: str | os.PathLike[str],
        *,
        encoding: str = "utf-8",
        errors: str = "strict",
    ) -> str:
        """Read and decode a regular file after checking the ``read`` capability."""
        return self.read_bytes(path).decode(encoding, errors)

    def write_bytes(self, path: str | os.PathLike[str], data: bytes) -> int:
        """Atomically replace a regular file after checking ``write`` capability.

        The temporary file and final rename use the same already-open parent
        directory. Existing symlink destinations are rejected rather than
        followed or replaced.
        """
        if not isinstance(data, bytes):
            raise TypeError("data must be bytes")
        parts = self._parts(path)
        resource = self._resource(parts)
        self._authorize("write", resource, os.fspath(path))
        parent_fd = self._open_parent(parts)
        temp_name = f".capfs-{secrets.token_hex(12)}.tmp"
        temp_fd: int | None = None
        try:
            try:
                target_stat = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                target_stat = None
            if target_stat is not None:
                if stat_module.S_ISLNK(target_stat.st_mode):
                    raise UnsafePathError(f"symlink path rejected: {path}")
                if not stat_module.S_ISREG(target_stat.st_mode):
                    raise UnsafePathError(f"not a regular file: {path}")

            temp_fd = os.open(
                temp_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
                0o600,
                dir_fd=parent_fd,
            )
            view = memoryview(data)
            written = 0
            while written < len(view):
                count = os.write(temp_fd, view[written:])
                if count == 0:
                    raise OSError("short write while committing sandbox file")
                written += count
            os.fsync(temp_fd)
            os.close(temp_fd)
            temp_fd = None
            os.replace(
                temp_name,
                parts[-1],
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
            )
            return written
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise UnsafePathError(f"symlink path rejected: {path}") from exc
            raise
        finally:
            if temp_fd is not None:
                os.close(temp_fd)
            try:
                os.unlink(temp_name, dir_fd=parent_fd)
            except FileNotFoundError:
                pass
            os.close(parent_fd)

    def write_text(
        self,
        path: str | os.PathLike[str],
        data: str,
        *,
        encoding: str = "utf-8",
        errors: str = "strict",
    ) -> int:
        """Encode and atomically write text after checking ``write`` capability."""
        if not isinstance(data, str):
            raise TypeError("data must be a string")
        return self.write_bytes(path, data.encode(encoding, errors))

    def list_dir(self, path: str | os.PathLike[str] = ".") -> tuple[str, ...]:
        """Return sorted direct child names after checking the ``list`` capability."""
        parts = self._parts(path, allow_root=True)
        resource = self._resource(parts)
        self._authorize("list", resource, os.fspath(path))
        directory_fd = self._open_directory(parts)
        try:
            return tuple(sorted(os.listdir(directory_fd)))
        finally:
            os.close(directory_fd)

    def stat(self, path: str | os.PathLike[str] = ".") -> os.stat_result:
        """Return metadata after checking the ``stat`` capability.

        Symlinks are not exposed as metadata entries; encountering one raises
        :class:`UnsafePathError` so adapters cannot use this method to probe an
        outside target.
        """
        parts = self._parts(path, allow_root=True)
        resource = self._resource(parts)
        self._authorize("stat", resource, os.fspath(path))
        if not parts:
            fd = self._duplicate_root()
            try:
                return os.fstat(fd)
            finally:
                os.close(fd)
        parent_fd = self._open_parent(parts)
        try:
            result = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
            if stat_module.S_ISLNK(result.st_mode):
                raise UnsafePathError(f"symlink path rejected: {path}")
            return result
        finally:
            os.close(parent_fd)

    def _authorize(self, action: str, resource: str, original_path: str) -> Decision:
        decision = self._policy.evaluate(
            PolicyRequest(
                action=action,
                kind=CapabilityKind.FILESYSTEM,
                resource=resource,
                invocation_id=self._invocation_id,
            )
        )
        if self._on_decision is not None:
            self._on_decision(decision)
        if not decision.allowed:
            raise FilesystemDeniedError(original_path, decision)
        return decision

    def _resource(self, parts: tuple[str, ...]) -> str:
        suffix = "/".join(parts)
        return f"{self._resource_root}/{suffix}" if suffix else self._resource_root

    @staticmethod
    def _parts(path: str | os.PathLike[str], *, allow_root: bool = False) -> tuple[str, ...]:
        raw = os.fspath(path)
        if not isinstance(raw, str):
            raise TypeError("filesystem paths must be strings")
        if "\x00" in raw or "\\" in raw or raw.startswith("/"):
            raise UnsafePathError(f"path must be relative and use POSIX separators: {raw!r}")
        if raw in ("", "."):
            if allow_root:
                return ()
            raise UnsafePathError("path must name a file inside the sandbox")
        parts = tuple(raw.split("/"))
        if any(part in ("", ".", "..") for part in parts):
            raise UnsafePathError(f"path traversal or empty component rejected: {raw!r}")
        return parts

    def _duplicate_root(self) -> int:
        with self._fd_lock:
            if self._closed:
                raise FilesystemError("capability filesystem is closed")
            return os.dup(self._root_fd)

    def _open_directory(self, parts: tuple[str, ...]) -> int:
        current_fd = self._duplicate_root()
        try:
            for part in parts:
                try:
                    entry = os.stat(part, dir_fd=current_fd, follow_symlinks=False)
                    if stat_module.S_ISLNK(entry.st_mode):
                        raise UnsafePathError(f"symlink path rejected: {part}")
                except FileNotFoundError:
                    raise
                try:
                    next_fd = os.open(part, _DIRECTORY_FLAGS, dir_fd=current_fd)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        try:
                            entry = os.stat(part, dir_fd=current_fd, follow_symlinks=False)
                        except OSError:
                            raise
                        if stat_module.S_ISLNK(entry.st_mode):
                            raise UnsafePathError(f"symlink path rejected: {part}") from exc
                    raise
                os.close(current_fd)
                current_fd = next_fd
            return current_fd
        except Exception:
            os.close(current_fd)
            raise

    def _open_parent(self, parts: tuple[str, ...]) -> int:
        return self._open_directory(parts[:-1])

