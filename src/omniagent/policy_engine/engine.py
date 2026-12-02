"""Bounded policy evaluation with global deny precedence and structured explanations."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

Effect = Literal["allow", "deny"]
_LIMITS = {"cpu", "memory_mb", "timeout"}


@dataclass(frozen=True)
class Action:
    name: str
    capabilities: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        _nonempty(self.name, "action name")
        _strings(self.capabilities, "action capabilities")


@dataclass(frozen=True)
class Subject:
    id: str
    capabilities: frozenset[str] = frozenset()
    context: dict[str, str] | None = None

    def __post_init__(self) -> None:
        _nonempty(self.id, "subject id")
        _strings(self.capabilities, "subject capabilities")
        _string_map(self.context or {}, "subject context")


@dataclass(frozen=True)
class Resource:
    id: str = ""
    kind: str = ""
    attributes: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not isinstance(self.kind, str):
            raise ValueError("resource id and kind must be strings")
        _string_map(self.attributes or {}, "resource attributes")


@dataclass(frozen=True)
class PolicyRule:
    id: str
    effect: Effect
    actions: tuple[str, ...] = ("*",)
    subjects: tuple[str, ...] = ("*",)
    resources: tuple[str, ...] = ("*",)
    capabilities: tuple[str, ...] = ()
    context: dict[str, str] | None = None
    limits: dict[str, float] | None = None
    expires_at: float | None = None
    reason: str = ""

    def __post_init__(self) -> None:
        _nonempty(self.id, "rule id")
        if self.effect not in ("allow", "deny"):
            raise ValueError("effect must be allow or deny")
        for label, values in (("actions", self.actions), ("subjects", self.subjects),
                              ("resources", self.resources), ("capabilities", self.capabilities)):
            _strings(values, label)
        _string_map(self.context or {}, "context")
        limits = self.limits or {}
        if not isinstance(limits, dict) or set(limits) - _LIMITS or any(
                not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or value < 0 for value in limits.values()):
            raise ValueError("limits must be finite nonnegative known resources")
        if self.expires_at is not None and (
                not isinstance(self.expires_at, (int, float)) or isinstance(self.expires_at, bool)
                or not math.isfinite(self.expires_at)):
            raise ValueError("expires_at must be a finite timestamp")
        if not isinstance(self.reason, str):
            raise ValueError("reason must be a string")


@dataclass(frozen=True)
class Policy:
    rules: tuple[PolicyRule, ...]
    max_rules: int = 1000

    def __post_init__(self) -> None:
        if (isinstance(self.max_rules, bool) or not isinstance(self.max_rules, int)
                or self.max_rules < 1 or len(self.rules) > self.max_rules):
            raise ValueError("policy max_rules must be positive and bound its rules")
        ids = [rule.id for rule in self.rules]
        if len(ids) != len(set(ids)):
            raise ValueError("rule ids must be unique")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Policy:
        if not isinstance(data, dict) or set(data) - {"rules", "max_rules"}:
            raise ValueError("policy must contain only rules and max_rules")
        rows, bound = data.get("rules"), data.get("max_rules", 1000)
        if (not isinstance(rows, list) or not isinstance(bound, int)
                or isinstance(bound, bool) or bound < 1):
            raise ValueError("rules must be an array and max_rules a positive integer")
        if len(rows) > bound:
            raise ValueError("policy exceeds max_rules")
        rules = tuple(_rule(row) for row in rows)
        return cls(rules, bound)

    @classmethod
    def load(cls, path: str | Path) -> Policy:
        return cls.from_dict(_read_object(path))


@dataclass(frozen=True)
class Decision:
    allowed: bool
    effect: str
    matched_rules: tuple[str, ...]
    rejected_conditions: tuple[dict[str, str], ...]
    effective_limits: dict[str, float]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _read_object(path: str | Path) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("JSON document must be an object")
    return value


def _nonempty(value: Any, label: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a nonempty string")


def _strings(values: Any, label: str) -> None:
    if not isinstance(values, (set, frozenset, tuple, list)) or any(
            not isinstance(item, str) or not item for item in values):
        raise ValueError(f"{label} must contain nonempty strings")


def _string_map(values: Any, label: str) -> None:
    if not isinstance(values, dict) or any(not isinstance(k, str) or not isinstance(v, str)
                                          for k, v in values.items()):
        raise ValueError(f"{label} must map strings to strings")


def _string_tuple(row: dict[str, Any], field: str, default: tuple[str, ...]) -> tuple[str, ...]:
    value = row.get(field, list(default))
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ValueError(f"{field} must be an array of nonempty strings")
    return tuple(value)


def _rule(raw: Any) -> PolicyRule:
    allowed = {"id", "effect", "actions", "subjects", "resources", "capabilities",
               "context", "limits", "expires_at", "reason"}
    if not isinstance(raw, dict) or set(raw) - allowed:
        raise ValueError("invalid policy rule")
    identifier, effect = raw.get("id"), raw.get("effect")
    if not isinstance(identifier, str) or not identifier:
        raise ValueError("rule id must be a nonempty string")
    if effect not in ("allow", "deny"):
        raise ValueError("effect must be allow or deny")
    context = raw.get("context", {})
    limits = raw.get("limits", {})
    expires = raw.get("expires_at")
    reason = raw.get("reason", "")
    _string_map(context, "context")
    if not isinstance(limits, dict) or set(limits) - _LIMITS:
        raise ValueError("limits contain an unknown resource")
    if any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or v < 0
           for v in limits.values()):
        raise ValueError("limits must be finite nonnegative numbers")
    if expires is not None and (not isinstance(expires, (int, float)) or isinstance(expires, bool)
                                or not math.isfinite(expires)):
        raise ValueError("expires_at must be a finite timestamp")
    if not isinstance(reason, str):
        raise ValueError("reason must be a string")
    return PolicyRule(identifier, effect, _string_tuple(raw, "actions", ("*",)),
                      _string_tuple(raw, "subjects", ("*",)),
                      _string_tuple(raw, "resources", ("*",)),
                      _string_tuple(raw, "capabilities", ()), dict(context), dict(limits),
                      expires, reason)


def evaluate(policy: Policy, *, action: Action, subject: Subject, resource: Resource,
             request_limits: dict[str, float] | None = None, now: float = 0,
             max_evaluations: int = 1000) -> Decision:
    """Evaluate a bounded prefix. Any matching deny defeats every matching allow."""
    if (isinstance(max_evaluations, bool) or not isinstance(max_evaluations, int)
            or max_evaluations < 0 or not isinstance(now, (int, float))
            or isinstance(now, bool) or not math.isfinite(now)):
        raise ValueError("evaluation bound and current time are invalid")
    requested = request_limits or {}
    if set(requested) - _LIMITS or any(not isinstance(v, (int, float)) or isinstance(v, bool)
                                       or not math.isfinite(v) or v < 0
                                       for v in requested.values()):
        raise ValueError("request limits must be finite nonnegative known resources")
    matched: list[PolicyRule] = []
    rejected: list[dict[str, str]] = []
    for rule in policy.rules[:max_evaluations]:
        conditions = (
            (rule.expires_at is not None and now >= rule.expires_at, "grant expired"),
            (action.name not in rule.actions and "*" not in rule.actions, "action mismatch"),
            (subject.id not in rule.subjects and "*" not in rule.subjects, "subject mismatch"),
            (resource.id not in rule.resources and "*" not in rule.resources, "resource mismatch"),
            (not set(rule.capabilities).issubset(subject.capabilities | action.capabilities),
             "missing capabilities"),
            (any((subject.context or {}).get(k) != v for k, v in (rule.context or {}).items()),
             "context mismatch"),
            (any(key in requested and requested[key] > limit
                 for key, limit in (rule.limits or {}).items()), "resource limit exceeded"),
        )
        failures = [reason for failed, reason in conditions if failed]
        if failures:
            rejected.extend({"rule_id": rule.id, "condition": failure} for failure in failures)
        else:
            matched.append(rule)
    evaluated = len(policy.rules[:max_evaluations])
    if evaluated < len(policy.rules):
        rejected.append({"rule_id": "", "condition": "evaluation bound reached"})
    denies = [rule for rule in matched if rule.effect == "deny"]
    allows = [rule for rule in matched if rule.effect == "allow"]
    allowed = bool(allows) and not denies
    effective: dict[str, float] = {}
    for rule in allows if allowed else []:
        for key, limit in (rule.limits or {}).items():
            effective[key] = min(effective.get(key, limit), limit)
    decided = denies or allows
    reason = "no applicable allow rule"
    if decided:
        reason = decided[0].reason or (
            "explicit deny rule matched" if denies else "allow rule matched"
        )
    return Decision(allowed, "allow" if allowed else "deny", tuple(r.id for r in matched),
                    tuple(rejected), effective, reason)
