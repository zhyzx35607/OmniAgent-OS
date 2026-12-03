"""Typed, deterministic capability policy evaluation.

The policy layer is deliberately small: an invocation asks for one operation on
one resource, and policy rules either grant or deny that exact request. Rules
are deny-by-default, deny-overrides, and have stable specificity and tie-break
semantics so decisions can be replayed and audited.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Literal


class CapabilityKind(StrEnum):
    """The kinds of authority that can be requested by a tool invocation."""

    FILESYSTEM = "filesystem"
    PROCESS = "process"
    NETWORK = "network"


Effect = Literal["allow", "deny"]
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_MAX_RESOURCE = 2048
_MAX_REASON = 1024
_MAX_RULES = 4096
_MAX_METADATA = 64
_MAX_METADATA_VALUE = 1024


def _valid_name(value: object, label: str) -> str:
    if not isinstance(value, str) or not _NAME_RE.fullmatch(value):
        raise ValueError(f"{label} must be a nonempty identifier of at most 128 characters")
    return value


def _valid_resource(value: object, kind: CapabilityKind, *, pattern: bool) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_RESOURCE
        or "\x00" in value
        or any(ord(char) < 32 for char in value)
    ):
        raise ValueError(
            f"resource must be a nonempty string of at most {_MAX_RESOURCE} characters"
        )
    if not pattern:
        return value
    if value == "*":
        return value
    if "*" not in value:
        return value
    if kind is CapabilityKind.FILESYSTEM and value.endswith("/**"):
        root = value[:-3]
        if root and "*" not in root and ".." not in PurePosixPath(root).parts:
            return value
    raise ValueError("wildcards must be the whole resource '*' or a filesystem subtree 'root/**'")


def _freeze_metadata(metadata: Mapping[str, str] | None) -> Mapping[str, str]:
    if metadata is None:
        return MappingProxyType({})
    if not isinstance(metadata, Mapping) or len(metadata) > _MAX_METADATA:
        raise ValueError(f"metadata must be a map with at most {_MAX_METADATA} entries")
    result: dict[str, str] = {}
    for key, value in metadata.items():
        _valid_name(key, "metadata key")
        if not isinstance(value, str) or len(value) > _MAX_METADATA_VALUE:
            raise ValueError("metadata values must be strings of at most 1024 characters")
        result[key] = value
    return MappingProxyType(dict(sorted(result.items())))


@dataclass(frozen=True, slots=True)
class Capability:
    """An explicit resource and operation scope for one capability kind.

    Resource wildcards are intentionally narrow: ``*`` grants any resource
    only when written explicitly, while filesystem ``root/**`` grants that
    path and its descendants. Partial globs are rejected.
    """

    kind: CapabilityKind
    resource: str
    operations: tuple[str, ...]

    def __post_init__(self) -> None:
        try:
            kind = CapabilityKind(self.kind)
        except (TypeError, ValueError) as exc:
            raise ValueError("kind must be filesystem, process, or network") from exc
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "resource", _valid_resource(self.resource, kind, pattern=True))
        if not isinstance(self.operations, (tuple, list)) or not 1 <= len(self.operations) <= 64:
            raise ValueError("operations must contain 1 to 64 operation names")
        operations = tuple(
            "*" if item == "*" else _valid_name(item, "operation") for item in self.operations
        )
        if len(set(operations)) != len(operations):
            raise ValueError("operations must be unique")
        if "*" in operations and operations != ("*",):
            raise ValueError("the operation wildcard '*' must be used by itself")
        object.__setattr__(self, "operations", tuple(sorted(operations)))

    def covers(self, request: PolicyRequest) -> bool:
        """Return whether this capability covers a request, without policy effects."""
        return (
            self.kind is request.kind
            and ("*" in self.operations or request.action in self.operations)
            and _resource_matches(self.kind, self.resource, request.resource)
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "operations": list(self.operations),
            "resource": self.resource,
        }


@dataclass(frozen=True, slots=True)
class PolicyRule:
    """One explicit allow or deny for a typed capability."""

    id: str
    effect: Effect
    capability: Capability
    reason: str = ""

    def __post_init__(self) -> None:
        _valid_name(self.id, "rule id")
        if self.effect not in ("allow", "deny"):
            raise ValueError("effect must be 'allow' or 'deny'")
        if not isinstance(self.capability, Capability):
            raise ValueError("capability must be a Capability")
        if not isinstance(self.reason, str) or len(self.reason) > _MAX_REASON:
            raise ValueError(f"reason must be a string of at most {_MAX_REASON} characters")

    def to_dict(self) -> dict[str, object]:
        return {
            "capability": self.capability.to_dict(),
            "effect": self.effect,
            "id": self.id,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class PolicyRequest:
    """A single operation a tool adapter wants to perform."""

    action: str
    kind: CapabilityKind
    resource: str
    invocation_id: str = ""
    metadata: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _valid_name(self.action, "action")
        try:
            kind = CapabilityKind(self.kind)
        except (TypeError, ValueError) as exc:
            raise ValueError("kind must be filesystem, process, or network") from exc
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "resource", _valid_resource(self.resource, kind, pattern=False))
        if not isinstance(self.invocation_id, str) or len(self.invocation_id) > 256:
            raise ValueError("invocation_id must be a string of at most 256 characters")
        object.__setattr__(self, "metadata", _freeze_metadata(self.metadata))

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "invocation_id": self.invocation_id,
            "kind": self.kind.value,
            "metadata": dict(self.metadata),
            "resource": self.resource,
        }


def _resource_matches(kind: CapabilityKind, pattern: str, resource: str) -> bool:
    if pattern == "*" or pattern == resource:
        return True
    if kind is not CapabilityKind.FILESYSTEM or not pattern.endswith("/**"):
        return False
    # A subtree rule only matches canonical paths. This prevents traversal
    # spellings from gaining authority even if a caller bypasses path handling.
    requested = PurePosixPath(resource)
    root = PurePosixPath(pattern[:-3])
    if ".." in requested.parts or ".." in root.parts:
        return False
    try:
        requested.relative_to(root)
    except ValueError:
        return False
    return True


def _specificity(rule: PolicyRule) -> tuple[int, int, int]:
    capability = rule.capability
    if capability.resource == "*":
        resource_rank, resource_length = 0, 0
    elif capability.resource.endswith("/**"):
        root = capability.resource[:-3]
        resource_rank, resource_length = 1, len(PurePosixPath(root).parts)
    else:
        resource_rank, resource_length = 2, len(capability.resource)
    operation_rank = 0 if capability.operations == ("*",) else 1
    return resource_rank, resource_length, operation_rank


@dataclass(frozen=True, slots=True)
class Decision:
    """Auditable result of evaluating one request against one policy."""

    allowed: bool
    reason: str
    rule_id: str | None
    policy_fingerprint: str
    request: PolicyRequest

    def to_dict(self) -> dict[str, object]:
        return {
            "allowed": self.allowed,
            "policy_fingerprint": self.policy_fingerprint,
            "reason": self.reason,
            "request": self.request.to_dict(),
            "rule_id": self.rule_id,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


@dataclass(frozen=True, slots=True)
class Policy:
    """Immutable capability rules evaluated with deny-by-default semantics."""

    rules: tuple[PolicyRule, ...] = ()
    max_rules: int = _MAX_RULES

    def __post_init__(self) -> None:
        if not isinstance(self.rules, (tuple, list)):
            raise ValueError("rules must be a tuple or list of PolicyRule values")
        rules = tuple(self.rules)
        if (
            not isinstance(self.max_rules, int)
            or isinstance(self.max_rules, bool)
            or not 1 <= self.max_rules <= _MAX_RULES
            or len(rules) > self.max_rules
            or not all(isinstance(rule, PolicyRule) for rule in rules)
        ):
            raise ValueError(
                f"rules must contain at most max_rules (1..{_MAX_RULES}) PolicyRule values"
            )
        if len({rule.id for rule in rules}) != len(rules):
            raise ValueError("rule ids must be unique")
        object.__setattr__(self, "rules", rules)

    @property
    def fingerprint(self) -> str:
        payload = json.dumps(
            self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    def to_dict(self) -> dict[str, object]:
        # Rule order has no evaluation meaning; sorting makes the fingerprint
        # independent of construction order.
        return {"rules": [rule.to_dict() for rule in sorted(self.rules, key=lambda r: r.id)]}

    def evaluate(self, request: PolicyRequest) -> Decision:
        if not isinstance(request, PolicyRequest):
            raise TypeError("request must be a PolicyRequest")
        matching = [rule for rule in self.rules if rule.capability.covers(request)]
        denies = [rule for rule in matching if rule.effect == "deny"]
        if denies:
            winner = min(
                denies,
                key=lambda rule: (*(-part for part in _specificity(rule)), rule.id),
            )
            return Decision(
                allowed=False,
                reason=winner.reason or "denied by matching policy rule",
                rule_id=winner.id,
                policy_fingerprint=self.fingerprint,
                request=request,
            )
        allows = [rule for rule in matching if rule.effect == "allow"]
        if allows:
            winner = min(
                allows,
                key=lambda rule: (*(-part for part in _specificity(rule)), rule.id),
            )
            return Decision(
                allowed=True,
                reason=winner.reason or "allowed by matching policy rule",
                rule_id=winner.id,
                policy_fingerprint=self.fingerprint,
                request=request,
            )
        return Decision(
            allowed=False,
            reason="no matching policy rule; denied by default",
            rule_id=None,
            policy_fingerprint=self.fingerprint,
            request=request,
        )

