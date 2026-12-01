"""Validated capability registry value objects."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}$")


@dataclass(frozen=True, order=True)
class Version:
    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, value: str) -> Version:
        match = _VERSION.fullmatch(value)
        if match is None:
            raise ValueError(f"invalid semantic version: {value!r}")
        return cls(*(int(part) for part in match.groups()))

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


@dataclass(frozen=True)
class VersionRange:
    """Inclusive lower and exclusive upper semantic-version bounds."""

    minimum: Version | None = None
    maximum_exclusive: Version | None = None

    def __post_init__(self) -> None:
        if (
            self.minimum is not None
            and self.maximum_exclusive is not None
            and self.minimum >= self.maximum_exclusive
        ):
            raise ValueError("version range must have minimum < maximum_exclusive")

    @classmethod
    def parse(cls, value: str) -> VersionRange:
        if value == "*":
            return cls()
        if value.startswith(">="):
            lower, separator, upper = value[2:].partition(" <")
            if not separator:
                return cls(minimum=Version.parse(lower))
            return cls(Version.parse(lower), Version.parse(upper))
        if value.startswith("^"):
            lower = Version.parse(value[1:])
            upper = Version(lower.major + 1, 0, 0)
            return cls(lower, upper)
        exact = Version.parse(value)
        return cls(exact, Version(exact.major, exact.minor, exact.patch + 1))

    def contains(self, version: Version) -> bool:
        return (self.minimum is None or version >= self.minimum) and (
            self.maximum_exclusive is None or version < self.maximum_exclusive
        )

    def to_dict(self) -> dict[str, str | None]:
        return {
            "minimum": str(self.minimum) if self.minimum is not None else None,
            "maximum_exclusive": (
                str(self.maximum_exclusive) if self.maximum_exclusive is not None else None
            ),
        }


@dataclass(frozen=True)
class Capability:
    name: str
    version: Version

    def __post_init__(self) -> None:
        _validate_name(self.name, "capability name")

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "version": str(self.version)}


@dataclass(frozen=True)
class ExecutionConstraints:
    platforms: frozenset[str] = frozenset()
    labels: tuple[tuple[str, str], ...] = ()
    max_memory_mb: int | None = None

    def __post_init__(self) -> None:
        if self.max_memory_mb is not None and self.max_memory_mb <= 0:
            raise ValueError("max_memory_mb must be positive")
        for item in self.platforms:
            _validate_name(item, "platform")
        keys = [key for key, _ in self.labels]
        if len(keys) != len(set(keys)):
            raise ValueError("constraint labels must have unique keys")

    def to_dict(self) -> dict[str, Any]:
        return {
            "platforms": sorted(self.platforms),
            "labels": {key: value for key, value in sorted(self.labels)},
            "max_memory_mb": self.max_memory_mb,
        }


@dataclass(frozen=True)
class Revocation:
    revoked: bool = False
    reason: str | None = None
    revision: int = 0

    def __post_init__(self) -> None:
        if self.revision < 0:
            raise ValueError("revocation revision must be nonnegative")
        if self.revoked and not self.reason:
            raise ValueError("revoked entries require a reason")

    def to_dict(self) -> dict[str, Any]:
        return {"revoked": self.revoked, "reason": self.reason, "revision": self.revision}


@dataclass(frozen=True)
class Provider:
    provider_id: str
    version: Version
    capabilities: tuple[Capability, ...]
    constraints: ExecutionConstraints = ExecutionConstraints()
    revocation: Revocation = Revocation()
    revision: int = 1

    def __post_init__(self) -> None:
        _validate_name(self.provider_id, "provider id")
        if self.revision <= 0:
            raise ValueError("provider revision must be positive")
        names = [capability.name for capability in self.capabilities]
        if len(names) != len(set(names)):
            raise ValueError("provider capabilities must have unique names")

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "version": str(self.version),
            "capabilities": [
                cap.to_dict() for cap in sorted(self.capabilities, key=lambda cap: cap.name)
            ],
            "constraints": self.constraints.to_dict(),
            "revocation": self.revocation.to_dict(),
            "revision": self.revision,
        }


def _validate_name(value: str, field: str) -> None:
    if not _NAME.fullmatch(value):
        raise ValueError(f"invalid {field}: {value!r}")
