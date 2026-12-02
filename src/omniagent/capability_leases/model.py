"""Typed, time-bounded authority granted to a running agent tool."""

from __future__ import annotations

import math
from dataclasses import dataclass


def _text(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


@dataclass(frozen=True, order=True)
class ResourceScope:
    resource: str
    path: str = "*"

    def __post_init__(self) -> None:
        _text(self.resource, "resource")
        _text(self.path, "path")

    def contains(self, requested: ResourceScope) -> bool:
        if self.resource != requested.resource:
            return False
        if self.path == "*":
            return True
        if self.path.endswith("/*"):
            prefix = self.path[:-1]
            return requested.path.startswith(prefix)
        return self.path == requested.path

    def to_dict(self) -> dict[str, str]:
        return {"resource": self.resource, "path": self.path}


@dataclass(frozen=True)
class CapabilityLease:
    lease_id: str
    issuer: str
    subject: str
    tools: frozenset[str]
    scopes: tuple[ResourceScope, ...]
    expires_at: float
    generation: int
    revoked: bool = False
    revocation_reason: str | None = None

    def __post_init__(self) -> None:
        for name in ("lease_id", "issuer", "subject"):
            _text(getattr(self, name), name)
        if not self.tools or any(
            not isinstance(tool, str) or not tool.strip() for tool in self.tools
        ):
            raise ValueError("tools must contain non-empty names")
        if not self.scopes or any(not isinstance(scope, ResourceScope) for scope in self.scopes):
            raise ValueError("scopes must contain ResourceScope values")
        if (
            isinstance(self.expires_at, bool)
            or not isinstance(self.expires_at, (int, float))
            or not math.isfinite(self.expires_at)
        ):
            raise ValueError("expires_at must be finite")
        if (
            isinstance(self.generation, bool)
            or not isinstance(self.generation, int)
            or self.generation < 1
        ):
            raise ValueError("generation must be a positive integer")
        if self.revoked and not self.revocation_reason:
            raise ValueError("revoked leases require a reason")

    def to_dict(self) -> dict[str, object]:
        return {
            "lease_id": self.lease_id,
            "issuer": self.issuer,
            "subject": self.subject,
            "tools": sorted(self.tools),
            "scopes": [scope.to_dict() for scope in sorted(self.scopes)],
            "expires_at": self.expires_at,
            "generation": self.generation,
            "revoked": self.revoked,
            "revocation_reason": self.revocation_reason,
        }
