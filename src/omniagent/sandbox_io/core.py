"""Deterministic authorization and bounded audit replay for sandbox I/O."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

MAX_LINE_BYTES = 16_384
MAX_RECORDS = 100_000
MAX_AUDIT_RECORDS = 10_000
MAX_DETAIL = 256


@dataclass(frozen=True)
class FileGrant:
    path: str
    read: bool = False
    write: bool = False

    def __post_init__(self) -> None:
        if not self.path or not (self.read or self.write):
            raise ValueError("file grant requires a path and read or write access")
        if not Path(self.path).is_absolute():
            raise ValueError("file grant paths must be absolute")


@dataclass(frozen=True)
class NetworkGrant:
    host: str
    ports: tuple[int, ...] = ()
    scheme: str | None = None
    subdomains: bool = False

    def __post_init__(self) -> None:
        if not self.host or any(port < 1 or port > 65535 for port in self.ports):
            raise ValueError("network grant requires a host and valid ports")
        if self.scheme not in (None, "http", "https"):
            raise ValueError("scheme must be http or https")


@dataclass(frozen=True)
class CapabilityManifest:
    version: int
    read: tuple[FileGrant, ...] = ()
    write: tuple[FileGrant, ...] = ()
    network: tuple[NetworkGrant, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.version, bool) or self.version < 1:
            raise ValueError("manifest version must be a positive integer")
        if any(not grant.read for grant in self.read):
            raise ValueError("read entries must grant read access")
        if any(not grant.write for grant in self.write):
            raise ValueError("write entries must grant write access")

    @classmethod
    def from_dict(cls, value: Any) -> CapabilityManifest:
        if not isinstance(value, dict) or set(value) != {"version", "read", "write", "network"}:
            raise ValueError("manifest requires version, read, write, and network")
        return cls(value["version"], tuple(FileGrant(**v) for v in value["read"]),
                   tuple(FileGrant(**v) for v in value["write"]),
                   tuple(NetworkGrant(**{**v, "ports": tuple(v.get("ports", ()))})
                         for v in value["network"]))

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "read": [asdict(v) for v in self.read],
                "write": [asdict(v) for v in self.write],
                "network": [asdict(v) for v in self.network]}


@dataclass(frozen=True)
class IORequest:
    run_id: str
    operation: Literal["read", "write", "network"]
    target: str

    def __post_init__(self) -> None:
        if not self.run_id or len(self.run_id) > 128 or "\x00" in self.run_id:
            raise ValueError("run_id must contain 1..128 characters")
        if self.operation not in {"read", "write", "network"} or not self.target:
            raise ValueError("invalid I/O request")
        if len(self.target) > 4096 or "\x00" in self.target:
            raise ValueError("target exceeds request bounds")

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    policy_version: int
    policy_id: str


@dataclass(frozen=True)
class DecisionRecord:
    run_id: str
    request: dict[str, str]
    policy_version: int
    policy_id: str
    allowed: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _policy_id(manifest: CapabilityManifest) -> str:
    data = json.dumps(manifest.to_dict(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _canonical_target(target: str) -> Path:
    supplied = Path(target)
    if not supplied.is_absolute() or ".." in supplied.parts:
        raise ValueError("path traversal or relative path")
    absolute = Path(os.path.abspath(target))
    # Resolve each existing component, including symlinks, and retain nonexistent tail.
    missing: list[str] = []
    current = absolute
    while not current.exists() and not current.is_symlink():
        missing.append(current.name)
        current = current.parent
    resolved = current.resolve(strict=True)
    return resolved.joinpath(*reversed(missing))


def _open_authorized(path: str, flags: int, mode: int = 0o600) -> int:
    """Open through directory descriptors so symlinks cannot change after checking."""
    target = _canonical_target(path)
    parts = target.parts
    directory_fd = os.open(parts[0], os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        for component in parts[1:-1]:
            next_fd = os.open(component, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) |
                              getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = next_fd
        return os.open(parts[-1], flags | getattr(os, "O_NOFOLLOW", 0), mode,
                       dir_fd=directory_fd)
    finally:
        os.close(directory_fd)


def _path_matches(grant: str, target: Path) -> bool:
    try:
        grant_path = _canonical_target(grant)
        return target == grant_path or target.is_relative_to(grant_path)
    except (OSError, ValueError, RuntimeError):
        return False


def _host(value: str) -> str:
    candidate = value.rstrip(".").lower()
    try:
        return ipaddress.ip_address(candidate).compressed
    except ValueError:
        if (len(candidate) > 253 or
                any(not label or len(label) > 63 for label in candidate.split("."))):
            raise ValueError("invalid hostname") from None
        return candidate


def authorize(manifest: CapabilityManifest, request: IORequest) -> Decision:
    policy_id = _policy_id(manifest)
    allow, reason = False, "undeclared_destination"
    if request.operation in {"read", "write"}:
        try:
            target = _canonical_target(request.target)
            entries = manifest.read if request.operation == "read" else manifest.write
            allow = any(_path_matches(entry.path, target) for entry in entries)
            reason = "allowed" if allow else "undeclared_destination"
        except (OSError, ValueError, RuntimeError):
            reason = "path_traversal"
    else:
        try:
            parsed = urlsplit(request.target)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
                raise ValueError("invalid network URL")
            hostname = _host(parsed.hostname)
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            for entry in manifest.network:
                grant_host = _host(entry.host)
                host_ok = hostname == grant_host or (entry.subdomains and
                           hostname.endswith("." + grant_host))
                if (host_ok and (entry.scheme is None or entry.scheme == parsed.scheme) and
                        (not entry.ports or port in entry.ports)):
                    allow = True
                    break
            reason = "allowed" if allow else "undeclared_destination"
        except (ValueError, UnicodeError):
            reason = "invalid_network_destination"
    return Decision(allow, reason, manifest.version, policy_id)


class SandboxIOBroker:
    """Authorize each explicit I/O request and retain a bounded audit trail."""

    def __init__(self, manifest: CapabilityManifest):
        self.manifest = manifest
        self._records: list[DecisionRecord] = []

    @property
    def records(self) -> tuple[DecisionRecord, ...]:
        return tuple(self._records)

    def authorize(self, request: IORequest) -> Decision:
        decision = authorize(self.manifest, request)
        if len(self._records) < MAX_AUDIT_RECORDS:
            self._records.append(DecisionRecord(request.run_id, request.to_dict(),
                                                decision.policy_version, decision.policy_id,
                                                decision.allowed, decision.reason))
        return decision

    def read_bytes(self, run_id: str, path: str, *, max_bytes: int = 1_048_576) -> bytes:
        request = IORequest(run_id, "read", path)
        decision = self.authorize(request)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        if max_bytes < 0:
            raise ValueError("max_bytes must be nonnegative")
        descriptor = _open_authorized(path, os.O_RDONLY)
        with os.fdopen(descriptor, "rb") as stream:
            return stream.read(max_bytes + 1)[:max_bytes]

    def write_bytes(self, run_id: str, path: str, data: bytes) -> None:
        request = IORequest(run_id, "write", path)
        decision = self.authorize(request)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        descriptor = _open_authorized(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)

    def authorize_network(self, run_id: str, url: str) -> Decision:
        return self.authorize(IORequest(run_id, "network", url))

    def decision_jsonl(self) -> str:
        return "".join(json.dumps(row.to_dict(), sort_keys=True, separators=(",", ":")) + "\n"
                       for row in self._records)


def replay_jsonl(source: str | Path, baseline: CapabilityManifest,
                 candidate: CapabilityManifest | None = None) -> str:
    """Evaluate bounded JSONL requests against baseline and optional revised policy."""
    results: list[dict[str, Any]] = []
    with Path(source).open("rb") as stream:
        for number, line in enumerate(stream, 1):
            if number > MAX_RECORDS:
                raise ValueError("replay record limit exceeded")
            if len(line) > MAX_LINE_BYTES:
                raise ValueError(f"line {number} exceeds size limit")
            try:
                value = json.loads(line)
                if set(value) != {"run_id", "operation", "target", "policy_version"}:
                    raise ValueError("invalid request fields")
                request = IORequest(value["run_id"], value["operation"], value["target"])
                if value["policy_version"] != baseline.version:
                    raise ValueError("request policy_version does not match baseline")
            except (json.JSONDecodeError, TypeError, KeyError) as exc:
                raise ValueError(f"invalid JSONL record at line {number}") from exc
            before = authorize(baseline, request)
            row: dict[str, Any] = {"run_id": request.run_id, "request": request.to_dict(),
                                   "baseline": asdict(before)}
            if candidate is not None:
                after = authorize(candidate, request)
                row["candidate"] = asdict(after)
                row["changed"] = (before.allowed != after.allowed or
                                  before.policy_id != after.policy_id)
            results.append(row)
    report = {"schema_version": 1, "results": results,
              "changes": sum(bool(row.get("changed")) for row in results)}
    return json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n"
