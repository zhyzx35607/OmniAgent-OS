"""Typed requests, grants, and stable audit decisions for sandbox brokering."""

from __future__ import annotations

import ipaddress
import math
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


class DecisionKind(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    LIMIT = "limit"


class ReasonCode(StrEnum):
    ALLOWED = "allowed"
    NO_POLICY = "no_policy"
    CAPABILITY_DENIED = "capability_denied"
    PATH_ESCAPE = "path_escape"
    NETWORK_DESTINATION_DENIED = "network_destination_denied"
    RESOURCE_LIMIT = "resource_limit"
    CANCELLED = "cancelled"
    BACKEND_FAILURE = "backend_failure"
    WALL_TIMEOUT = "wall_timeout"
    CPU_LIMIT = "cpu_limit"
    MEMORY_LIMIT = "memory_limit"
    FILESYSTEM_LIMIT = "filesystem_limit"
    OUTPUT_LIMIT = "output_limit"


@dataclass(frozen=True)
class FilesystemCapability:
    path: str
    read: bool = False
    write: bool = False

    def __post_init__(self) -> None:
        if not self.read and not self.write:
            raise ValueError("filesystem capability must grant read or write")


@dataclass(frozen=True)
class ProcessCapability:
    executable: str
    args: tuple[str, ...] = ()


@dataclass(frozen=True)
class NetworkCapability:
    scheme: str
    host: str
    ports: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if self.scheme not in {"http", "https"} or not self.host:
            raise ValueError("network rule needs http/https scheme and host")
        if any(not 1 <= port <= 65535 for port in self.ports):
            raise ValueError("network ports must be in 1..65535")


@dataclass(frozen=True)
class ResourceLimits:
    wall_seconds: float = 5.0
    cpu_seconds: int = 0
    memory_bytes: int = 0
    output_bytes: int = 65536
    process_count: int = 1
    filesystem_bytes: int = 0

    def __post_init__(self) -> None:
        if not math.isfinite(self.wall_seconds) or self.wall_seconds <= 0:
            raise ValueError("wall_seconds must be positive and finite")
        if min(self.cpu_seconds, self.memory_bytes, self.filesystem_bytes, self.output_bytes) < 0:
            raise ValueError("resource limits must be nonnegative")
        if self.output_bytes == 0:
            raise ValueError("output_bytes must be positive")
        if self.process_count < 1:
            raise ValueError("process_count must be positive")


@dataclass(frozen=True)
class Policy:
    filesystem: tuple[FilesystemCapability, ...] = ()
    processes: tuple[ProcessCapability, ...] = ()
    network: tuple[NetworkCapability, ...] = ()
    limits: ResourceLimits = ResourceLimits()


@dataclass(frozen=True)
class ExecutionRequest:
    run_id: str
    workspace: str
    command: tuple[str, ...]
    filesystem: tuple[FilesystemCapability, ...] = ()
    network: tuple[str, ...] = ()
    limits: ResourceLimits = ResourceLimits()

    def __post_init__(self) -> None:
        if not self.run_id or not self.command or any("\x00" in arg for arg in self.command):
            raise ValueError("run_id and a valid command are required")
        if not self.workspace:
            raise ValueError("workspace is required")


@dataclass(frozen=True)
class DecisionRecord:
    sequence: int
    run_id: str
    kind: DecisionKind
    reason_code: ReasonCode
    detail: str
    requested: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["kind"] = self.kind.value
        result["reason_code"] = self.reason_code.value
        return result


def normalize_destination(value: str) -> tuple[str, str, int]:
    parsed = urlsplit(value)
    if (parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname
            or parsed.username or parsed.password or parsed.fragment):
        raise ValueError("network destination must be an http(s) URL without credentials")
    scheme = parsed.scheme.lower()
    host = parsed.hostname.rstrip(".").lower()
    try:
        host = ipaddress.ip_address(host).compressed
    except ValueError:
        pass
    return scheme, host, parsed.port or (443 if scheme == "https" else 80)


def contained(root: Path, value: str) -> Path:
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise PermissionError("path outside workspace") from exc
    return resolved


def canonical_root(value: str) -> Path:
    root = Path(value).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("workspace must be an existing directory")
    return root
