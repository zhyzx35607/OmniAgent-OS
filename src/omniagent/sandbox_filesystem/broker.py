"""Run-scoped copy-on-write filesystem overlays for sandboxed tools."""

from __future__ import annotations

import json
import os
import stat
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any


class FilesystemError(Exception):
    """A typed error raised when an overlay operation cannot be completed."""

    def __init__(self, code: str, message: str | None = None):
        self.code = code
        super().__init__(message or code)


@dataclass(frozen=True)
class Quotas:
    max_bytes: int = 4_194_304
    max_files: int = 128
    max_operations: int = 10_000

    def __post_init__(self) -> None:
        if min(self.max_bytes, self.max_files, self.max_operations) < 0:
            raise ValueError("quotas must be nonnegative")


@dataclass(frozen=True)
class Usage:
    bytes: int
    files: int
    operations: int


class CopyOnWriteFilesystem:
    """A private staged view over an immutable directory tree."""

    def __init__(self, root: Path | str, quotas: Quotas | None = None):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("root must be a directory")
        self.quotas = quotas or Quotas()
        self._writes: dict[str, bytes] = {}
        self._deleted: set[str] = set()
        self._created_dirs: set[str] = set()
        self._deleted_dirs: set[str] = set()
        self._operations = 0
        self._closed = False
        self._lock = threading.RLock()

    @staticmethod
    def _path(value: str) -> str:
        if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
            raise FilesystemError("invalid_path")
        path = PurePosixPath(value)
        if path.is_absolute() or any(part in {"", ".."} for part in value.split("/")):
            raise FilesystemError("path_traversal")
        normalized = path.as_posix()
        if normalized == ".":
            raise FilesystemError("invalid_path")
        return normalized

    def _charge(self) -> None:
        if self._closed:
            raise FilesystemError("run_closed")
        if self._operations + 1 > self.quotas.max_operations:
            raise FilesystemError("operation_quota_exceeded")
        self._operations += 1

    def _backing(self, name: str, *, missing_ok: bool = False) -> Path:
        current = self.root
        parts = PurePosixPath(name).parts
        for index, part in enumerate(parts):
            current = current / part
            try:
                info = current.lstat()
            except FileNotFoundError:
                if missing_ok:
                    return current
                raise FilesystemError("not_found") from None
            if stat.S_ISLNK(info.st_mode):
                raise FilesystemError("symlink_denied")
            if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
                raise FilesystemError("not_a_directory")
        if any(name == parent or name.startswith(parent + "/")
               for parent in self._deleted_dirs):
            if missing_ok:
                return current
            raise FilesystemError("not_found")
        if not current.resolve(strict=False).is_relative_to(self.root):
            raise FilesystemError("path_escape")
        return current

    def _state(self) -> dict[str, bytes]:
        files: dict[str, bytes] = {}
        for directory, dirs, names in os.walk(self.root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not (Path(directory) / d).is_symlink())
            for name in sorted(names):
                path = Path(directory) / name
                if path.is_symlink() or not path.is_file():
                    continue
                relative = path.relative_to(self.root).as_posix()
                files[relative] = path.read_bytes()
        for name in self._deleted:
            files.pop(name, None)
        for directory in self._deleted_dirs:
            files = {name: data for name, data in files.items()
                     if not name.startswith(directory + "/")}
        files.update(self._writes)
        return files

    @property
    def usage(self) -> Usage:
        with self._lock:
            files = self._state()
            return Usage(sum(map(len, files.values())), len(files), self._operations)

    def read(self, path: str) -> bytes:
        with self._lock:
            name = self._path(path)
            self._charge()
            if name in self._writes:
                return self._writes[name]
            if name in self._deleted:
                raise FilesystemError("not_found")
            target = self._backing(name)
            try:
                if not target.is_file():
                    raise FilesystemError("not_a_file")
                return target.read_bytes()
            except OSError as exc:
                raise FilesystemError("io_error", str(exc)) from exc

    def write(self, path: str, data: bytes) -> None:
        with self._lock:
            name = self._path(path)
            if not isinstance(data, bytes):
                raise FilesystemError("invalid_data")
            self._charge()
            target = self._backing(name, missing_ok=True)
            if target.exists() and name not in self._deleted and not target.is_file():
                raise FilesystemError("not_a_file")
            old = self._writes.get(name)
            self._writes[name] = data
            self._deleted.discard(name)
            files = self._state()
            exceeds_files = len(files) > self.quotas.max_files
            exceeds_bytes = sum(map(len, files.values())) > self.quotas.max_bytes
            if exceeds_files or exceeds_bytes:
                if old is None:
                    self._writes.pop(name, None)
                else:
                    self._writes[name] = old
                raise FilesystemError("quota_exceeded")

    def mkdir(self, path: str, *, parents: bool = False) -> None:
        with self._lock:
            name = self._path(path)
            self._charge()
            parts = PurePosixPath(name).parts
            if parents:
                for index in range(1, len(parts)):
                    prefix = "/".join(parts[:index])
                    if prefix not in self._directories():
                        target = self._backing(prefix, missing_ok=True)
                        if target.exists():
                            raise FilesystemError("not_a_directory")
                        self._created_dirs.add(prefix)
            else:
                parent = "/".join(parts[:-1])
                if parent:
                    if parent not in self._directories():
                        target = self._backing(parent)
                        if not target.is_dir():
                            raise FilesystemError("not_a_directory")
            target = self._backing(name, missing_ok=True)
            if target.exists() or name in self._directories():
                raise FilesystemError("already_exists")
            self._created_dirs.add(name)

    def _directories(self) -> set[str]:
        result: set[str] = set()
        for directory, dirs, _ in os.walk(self.root, followlinks=False):
            for dirname in dirs:
                item = Path(directory) / dirname
                if not item.is_symlink():
                    result.add(item.relative_to(self.root).as_posix())
        result.update(self._created_dirs)
        result = {name for name in result
                  if not any(name == parent or name.startswith(parent + "/")
                             for parent in self._deleted_dirs)}
        return result

    def delete(self, path: str) -> None:
        with self._lock:
            name = self._path(path)
            self._charge()
            if name in self._directories():
                if any(item.startswith(name + "/") for item in self._state()):
                    raise FilesystemError("directory_not_empty")
                self._deleted_dirs.add(name)
                self._created_dirs.discard(name)
                return
            if name in self._writes:
                del self._writes[name]
                if not self._backing(name, missing_ok=True).exists():
                    return
            else:
                target = self._backing(name)
                if not target.is_file():
                    raise FilesystemError("not_a_file")
            self._deleted.add(name)

    def listdir(self, path: str = ".") -> list[str]:
        with self._lock:
            if path != ".":
                path = self._path(path)
            self._charge()
            prefix = "" if path == "." else path + "/"
            if prefix:
                directory = prefix[:-1]
                if directory not in self._directories():
                    target = self._backing(directory)
                    if not target.is_dir():
                        raise FilesystemError("not_a_directory")
            names = set()
            for name in self._state():
                if name.startswith(prefix):
                    remainder = name[len(prefix):]
                    if remainder:
                        names.add(remainder.split("/", 1)[0])
            for name in self._directories():
                if name.startswith(prefix):
                    remainder = name[len(prefix):]
                    if remainder:
                        names.add(remainder.split("/", 1)[0])
            return sorted(names)

    def commit(self) -> None:
        with self._lock:
            self._charge()
            changes = {name: data for name, data in sorted(self._writes.items())}
            old: dict[str, bytes | None] = {}
            try:
                for name in sorted(self._deleted | set(changes)):
                    target = self._backing(name, missing_ok=True)
                    old[name] = target.read_bytes() if target.is_file() else None
                for name in sorted(self._created_dirs, key=lambda value: (value.count("/"), value)):
                    (self.root / name).mkdir(exist_ok=True)
                for name in sorted(self._deleted):
                    target = self._backing(name, missing_ok=True)
                    if target.exists():
                        target.unlink()
                for name, data in changes.items():
                    target = self._backing(name, missing_ok=True)
                    target.parent.mkdir(parents=False, exist_ok=True)
                    temporary = target.with_name(target.name + ".omniagent-tmp")
                    temporary.write_bytes(data)
                    os.replace(temporary, target)
                deleted_dirs = sorted(
                    self._deleted_dirs, key=lambda value: (-value.count("/"), value)
                )
                for name in deleted_dirs:
                    target = self.root / name
                    if target.is_dir():
                        target.rmdir()
            except (OSError, FilesystemError) as exc:
                for name, data in old.items():
                    target = self.root / name
                    if data is None:
                        target.unlink(missing_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(data)
                raise FilesystemError("commit_failed", str(exc)) from exc
            self._closed = True

    def discard(self) -> None:
        with self._lock:
            self._charge()
            self._writes.clear()
            self._deleted.clear()
            self._created_dirs.clear()
            self._deleted_dirs.clear()
            self._closed = True


def replay(root: Path | str, records: list[dict[str, Any]], quotas: Quotas | None = None) -> str:
    fs = CopyOnWriteFilesystem(root, quotas)
    results: list[dict[str, Any]] = []
    for record in records:
        operation = record.get("op")
        path = record.get("path", ".")
        try:
            if operation == "read":
                value: Any = fs.read(path).decode("utf-8")
            elif operation == "write":
                fs.write(path, record["data"].encode("utf-8"))
                value = None
            elif operation == "delete":
                fs.delete(path)
                value = None
            elif operation == "mkdir":
                fs.mkdir(path, parents=bool(record.get("parents", False)))
                value = None
            elif operation == "listdir":
                value = fs.listdir(path)
            elif operation == "commit":
                fs.commit()
                value = None
            elif operation == "discard":
                fs.discard()
                value = None
            else:
                raise FilesystemError("invalid_operation")
            results.append({"ok": True, "op": operation, "path": path, "value": value})
        except (FilesystemError, UnicodeDecodeError, KeyError, AttributeError) as exc:
            code = exc.code if isinstance(exc, FilesystemError) else "invalid_data"
            results.append({"ok": False, "op": operation, "path": path, "error": code})
    usage = fs.usage if not fs._closed else Usage(0, 0, fs._operations)
    return json.dumps({"results": results, "usage": {"bytes": usage.bytes, "files": usage.files,
                                                       "operations": usage.operations}},
                      sort_keys=True, separators=(",", ":")) + "\n"
