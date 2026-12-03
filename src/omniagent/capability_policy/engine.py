"""Bounded deterministic policy evaluation for agent actions and tools."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from types import MappingProxyType
from typing import Any, Literal

Effect = Literal["allow", "deny", "require_approval"]
_LIMITS = frozenset({"cpu", "memory_mb", "timeout"})
_MAX_POLICY_BYTES = 16 * 1024 * 1024


def _name(value: Any, label: str) -> None:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise ValueError(f"{label} must be a nonempty string of at most 256 characters")


def _is_finite(value: int | float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _freeze_string_map(value: Any, label: str) -> Mapping[str, str]:
    if value is None:
        return MappingProxyType({})
    if (
        not isinstance(value, Mapping)
        or len(value) > 128
        or any(
            not isinstance(key, str)
            or len(key) > 256
            or not isinstance(item, str)
            or len(item) > 1024
            for key, item in value.items()
        )
    ):
        raise ValueError(f"{label} must be a bounded string map")
    return MappingProxyType(dict(value))


def _freeze_limits(value: Any, label: str) -> Mapping[str, float]:
    if value is None:
        return MappingProxyType({})
    if (
        not isinstance(value, Mapping)
        or set(value) - _LIMITS
        or any(
            not isinstance(amount, (int, float))
            or isinstance(amount, bool)
            or not _is_finite(amount)
            or amount < 0
            for amount in value.values()
        )
    ):
        raise ValueError(f"{label} must contain finite nonnegative known resource limits")
    return MappingProxyType(dict(value))


def _freeze_names(value: Any, label: str, *, maximum: int = 128) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)) or not 1 <= len(value) <= maximum:
        raise ValueError(f"{label} must contain 1 to {maximum} entries")
    for item in value:
        _name(item, label)
    return tuple(value)


def _freeze_capabilities(value: Any, label: str) -> tuple[Capability, ...]:
    if (
        not isinstance(value, (tuple, list))
        or len(value) > 128
        or not all(isinstance(capability, Capability) for capability in value)
    ):
        raise ValueError(f"{label} must be a bounded capability list")
    return tuple(value)


@dataclass(frozen=True)
class Capability:
    name: str
    resource: str = "*"
    operations: tuple[str, ...] = ("*",)

    def __post_init__(self) -> None:
        _name(self.name, "capability name")
        _name(self.resource, "capability resource")
        if not isinstance(self.operations, (tuple, list)) or not 1 <= len(self.operations) <= 64:
            raise ValueError("capability operations must contain 1 to 64 entries")
        for operation in self.operations:
            _name(operation, "capability operation")
        object.__setattr__(self, "operations", tuple(self.operations))

    def covers(self, requested: Capability) -> bool:
        return (
            self.name == requested.name
            and (self.resource == "*" or self.resource == requested.resource)
            and ("*" in self.operations or set(requested.operations).issubset(self.operations))
        )


@dataclass(frozen=True)
class Principal:
    id: str
    capabilities: tuple[Capability, ...] = ()
    attributes: Mapping[str, str] | None = None

    def __post_init__(self) -> None:
        _name(self.id, "principal id")
        object.__setattr__(
            self, "capabilities", _freeze_capabilities(self.capabilities, "principal capabilities")
        )
        object.__setattr__(
            self, "attributes", _freeze_string_map(self.attributes, "principal attributes")
        )


@dataclass(frozen=True)
class EvaluationContext:
    action: str
    resource: str = "*"
    run_id: str = ""
    attributes: Mapping[str, str] | None = None
    requested_capabilities: tuple[Capability, ...] = ()
    resources: Mapping[str, float] | None = None
    now: float = 0

    def __post_init__(self) -> None:
        _name(self.action, "action")
        _name(self.resource, "resource")
        if not isinstance(self.run_id, str) or len(self.run_id) > 256:
            raise ValueError("run_id must be a string of at most 256 characters")
        object.__setattr__(
            self, "attributes", _freeze_string_map(self.attributes, "context attributes")
        )
        object.__setattr__(
            self,
            "requested_capabilities",
            _freeze_capabilities(self.requested_capabilities, "requested capabilities"),
        )
        object.__setattr__(self, "resources", _freeze_limits(self.resources, "requested resources"))
        if (
            not isinstance(self.now, (int, float))
            or isinstance(self.now, bool)
            or not _is_finite(self.now)
        ):
            raise ValueError("now must be a finite timestamp")


@dataclass(frozen=True)
class PolicyRule:
    id: str
    effect: Effect
    actions: tuple[str, ...] = ("*",)
    principals: tuple[str, ...] = ("*",)
    resources: tuple[str, ...] = ("*",)
    capabilities: tuple[Capability, ...] = ()
    context: Mapping[str, str] | None = None
    limits: Mapping[str, float] | None = None
    expires_at: float | None = None
    reason: str = ""
    principal_attributes: Mapping[str, str] | None = None
    run_id: str | None = None

    def __post_init__(self) -> None:
        _name(self.id, "rule id")
        if self.effect not in ("allow", "deny", "require_approval"):
            raise ValueError("effect must be allow, deny, or require_approval")
        for label in ("actions", "principals", "resources"):
            object.__setattr__(self, label, _freeze_names(getattr(self, label), label))
        object.__setattr__(
            self, "capabilities", _freeze_capabilities(self.capabilities, "rule capabilities")
        )
        object.__setattr__(self, "context", _freeze_string_map(self.context, "rule context"))
        object.__setattr__(
            self,
            "principal_attributes",
            _freeze_string_map(self.principal_attributes, "rule principal attributes"),
        )
        object.__setattr__(self, "limits", _freeze_limits(self.limits, "rule limits"))
        if self.expires_at is not None and (
            not isinstance(self.expires_at, (int, float))
            or isinstance(self.expires_at, bool)
            or not _is_finite(self.expires_at)
        ):
            raise ValueError("expires_at must be a finite timestamp")
        if not isinstance(self.reason, str) or len(self.reason) > 1024:
            raise ValueError("reason must be a string of at most 1024 characters")
        if self.run_id is not None:
            _name(self.run_id, "run id")


@dataclass(frozen=True)
class Policy:
    rules: tuple[PolicyRule, ...]
    max_rules: int = 1000

    def __post_init__(self) -> None:
        if not isinstance(self.rules, (tuple, list)):
            raise ValueError("policy rules must be a bounded rule list")
        object.__setattr__(self, "rules", tuple(self.rules))
        if (
            not isinstance(self.max_rules, int)
            or isinstance(self.max_rules, bool)
            or not 1 <= self.max_rules <= 10000
            or len(self.rules) > self.max_rules
            or not all(isinstance(rule, PolicyRule) for rule in self.rules)
        ):
            raise ValueError("policy rules must fit a max_rules bound between 1 and 10000")
        if len({rule.id for rule in self.rules}) != len(self.rules):
            raise ValueError("rule ids must be unique")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Policy:
        if not isinstance(data, dict) or set(data) - {"rules", "max_rules"}:
            raise ValueError("policy must contain only rules and max_rules")
        rows, bound = data.get("rules"), data.get("max_rules", 1000)
        if not isinstance(rows, list) or len(rows) > 10000:
            raise ValueError("rules must be an array of at most 10000 entries")
        if not isinstance(bound, int) or isinstance(bound, bool):
            raise ValueError("max_rules must be an integer")
        return cls(tuple(_parse_rule(row) for row in rows), bound)

    @classmethod
    def load(cls, path: str) -> Policy:
        with open(path, "rb") as source:
            content = source.read(_MAX_POLICY_BYTES + 1)
        if len(content) > _MAX_POLICY_BYTES:
            raise ValueError(f"policy file exceeds {_MAX_POLICY_BYTES} bytes")
        value = json.loads(content)
        return cls.from_dict(value)

    def fingerprint(self) -> str:
        payload = json.dumps(
            _canonical(self),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class Decision:
    outcome: Effect
    policy_fingerprint: str
    matched_rules: tuple[str, ...]
    explanations: tuple[dict[str, str], ...]
    effective_limits: dict[str, float]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _canonical(value: Any) -> Any:
    if isinstance(value, Capability):
        return {
            "name": value.name,
            "resource": value.resource,
            "operations": sorted(value.operations),
        }
    if isinstance(value, PolicyRule):
        return {
            "id": value.id,
            "effect": value.effect,
            "actions": sorted(value.actions),
            "principals": sorted(value.principals),
            "resources": sorted(value.resources),
            "capabilities": sorted(
                (_canonical(c) for c in value.capabilities),
                key=lambda c: json.dumps(c, sort_keys=True),
            ),
            "context": dict(value.context or {}),
            "limits": dict(value.limits or {}),
            "expires_at": value.expires_at,
            "reason": value.reason,
            "principal_attributes": dict(value.principal_attributes or {}),
            "run_id": value.run_id,
        }
    if isinstance(value, Policy):
        return {"max_rules": value.max_rules, "rules": [_canonical(r) for r in value.rules]}
    return value


def _parse_capability(raw: Any) -> Capability:
    if isinstance(raw, str):
        return Capability(raw)
    if not isinstance(raw, dict) or set(raw) - {"name", "resource", "operations"}:
        raise ValueError("invalid capability")
    operations = raw.get("operations", ["*"])
    if not isinstance(operations, list):
        raise ValueError("capability operations must be an array")
    return Capability(raw.get("name"), raw.get("resource", "*"), tuple(operations))


def _parse_rule(raw: Any) -> PolicyRule:
    fields = {
        "id",
        "effect",
        "actions",
        "principals",
        "resources",
        "capabilities",
        "context",
        "limits",
        "expires_at",
        "reason",
        "principal_attributes",
        "run_id",
    }
    if not isinstance(raw, dict) or set(raw) - fields:
        raise ValueError("invalid policy rule")

    def strings(field: str, default: list[str]) -> tuple[str, ...]:
        values = raw.get(field, default)
        if not isinstance(values, list):
            raise ValueError(f"{field} must be an array")
        return tuple(values)

    caps = raw.get("capabilities", [])
    if not isinstance(caps, list):
        raise ValueError("capabilities must be an array")
    return PolicyRule(
        raw.get("id"),
        raw.get("effect"),
        strings("actions", ["*"]),
        strings("principals", ["*"]),
        strings("resources", ["*"]),
        tuple(_parse_capability(cap) for cap in caps),
        raw.get("context", {}),
        raw.get("limits", {}),
        raw.get("expires_at"),
        raw.get("reason", ""),
        raw.get("principal_attributes", {}),
        raw.get("run_id"),
    )


def evaluate(
    policy: Policy, *, principal: Principal, context: EvaluationContext, max_evaluations: int = 1000
) -> Decision:
    if (
        not isinstance(policy, Policy)
        or not isinstance(principal, Principal)
        or not isinstance(context, EvaluationContext)
    ):
        raise ValueError("policy, principal, and context must use typed models")
    if (
        not isinstance(max_evaluations, int)
        or isinstance(max_evaluations, bool)
        or max_evaluations < 0
    ):
        raise ValueError("max_evaluations must be a nonnegative integer")
    matched: list[PolicyRule] = []
    explanations: list[dict[str, str]] = []
    for rule in policy.rules[:max_evaluations]:
        checks = (
            (rule.expires_at is not None and context.now >= rule.expires_at, "grant expired"),
            (context.action not in rule.actions and "*" not in rule.actions, "action mismatch"),
            (
                principal.id not in rule.principals and "*" not in rule.principals,
                "principal mismatch",
            ),
            (
                context.resource not in rule.resources and "*" not in rule.resources,
                "resource mismatch",
            ),
            (rule.run_id is not None and rule.run_id != context.run_id, "run id mismatch"),
            (
                any(
                    principal.attributes.get(key) != value
                    for key, value in (rule.principal_attributes or {}).items()
                ),
                "principal attribute mismatch",
            ),
            (
                any(
                    not any(grant.covers(required) for grant in principal.capabilities)
                    for required in rule.capabilities + context.requested_capabilities
                ),
                "missing capability",
            ),
            (
                any(
                    (context.attributes or {}).get(key) != value
                    for key, value in (rule.context or {}).items()
                ),
                "context mismatch",
            ),
            (
                any(
                    (context.resources or {}).get(key, 0) > ceiling
                    for key, ceiling in (rule.limits or {}).items()
                ),
                "resource ceiling exceeded",
            ),
        )
        failures = [reason for failed, reason in checks if failed]
        if failures:
            explanations.extend({"rule_id": rule.id, "condition": failure} for failure in failures)
        else:
            matched.append(rule)
    truncated = len(policy.rules) > max_evaluations
    if truncated:
        explanations.append({"rule_id": "", "condition": "evaluation bound reached"})
    denies = [rule for rule in matched if rule.effect == "deny"]
    approvals = [rule for rule in matched if rule.effect == "require_approval"]
    allows = [rule for rule in matched if rule.effect == "allow"]
    outcome: Effect = (
        "deny"
        if truncated or denies or not allows and not approvals
        else "require_approval"
        if approvals
        else "allow"
    )
    chosen = denies or approvals or allows
    limits: dict[str, float] = {}
    if outcome == "allow":
        for rule in allows:
            for key, limit in (rule.limits or {}).items():
                limits[key] = min(limits.get(key, limit), limit)
    if truncated and not denies:
        reason = "evaluation bound reached"
    elif chosen and chosen[0].reason:
        reason = chosen[0].reason
    else:
        reason = {
            "allow": "applicable allow rule matched",
            "deny": "explicit deny rule matched" if denies else "no applicable allow rule",
            "require_approval": "approval rule matched",
        }[outcome]
    return Decision(
        outcome,
        policy.fingerprint(),
        tuple(rule.id for rule in matched),
        tuple(explanations),
        limits,
        reason,
    )
