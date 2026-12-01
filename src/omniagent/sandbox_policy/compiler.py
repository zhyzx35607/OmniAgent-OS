"""Deterministic deny-by-default policy schema, compiler, and evaluator."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1


class PolicyError(ValueError):
    """Policy document is malformed or semantically invalid."""


@dataclass(frozen=True)
class ResourceLimits:
    cpu: float | None = None
    memory_mb: int | None = None
    timeout_seconds: float | None = None
    processes: int | None = None

    @classmethod
    def parse(cls, value: Any, where: str) -> ResourceLimits:
        if not isinstance(value, dict):
            raise PolicyError(f"{where}: expected object")
        _fields(value, {"cpu", "memory_mb", "timeout_seconds", "processes"}, where)
        for key, item in value.items():
            if (not isinstance(item, (int, float)) or isinstance(item, bool)
                    or not math.isfinite(item) or item <= 0):
                raise PolicyError(f"{where}.{key}: expected finite positive number")
            if key in {"memory_mb", "processes"} and not isinstance(item, int):
                raise PolicyError(f"{where}.{key}: expected integer")
        return cls(**value)

    def intersect(self, other: ResourceLimits) -> ResourceLimits:
        return ResourceLimits(**{
            key: min(x, y) if x is not None and y is not None else x if y is None else y
            for key, x in asdict(self).items() for y in [getattr(other, key)]
        })


@dataclass(frozen=True)
class PolicyRule:
    id: str
    effect: str
    capabilities: tuple[str, ...]
    tools: tuple[str, ...]
    filesystem: tuple[dict[str, Any], ...]
    process: tuple[str, ...]
    network: tuple[dict[str, Any], ...]
    limits: ResourceLimits
    priority: int = 0


@dataclass(frozen=True)
class Policy:
    version: int
    defaults: dict[str, Any]
    limits: ResourceLimits
    rules: tuple[PolicyRule, ...]

    @classmethod
    def from_dict(cls, document: Any) -> Policy:
        if not isinstance(document, dict):
            raise PolicyError("$: expected object")
        _fields(document, {"version", "defaults", "limits", "rules"}, "$")
        if document.get("version") != SCHEMA_VERSION:
            raise PolicyError(f"$.version: expected {SCHEMA_VERSION}")
        defaults = document.get("defaults", {})
        if not isinstance(defaults, dict):
            raise PolicyError("$.defaults: expected object")
        _fields(defaults, {"filesystem", "process", "network"}, "$.defaults")
        for key in ("filesystem", "process", "network"):
            if defaults.get(key, "deny") not in {"deny", "allow"}:
                raise PolicyError(f"$.defaults.{key}: expected deny or allow")
        limits = ResourceLimits.parse(document.get("limits", {}), "$.limits")
        rules_raw = document.get("rules", [])
        if not isinstance(rules_raw, list):
            raise PolicyError("$.rules: expected array")
        rules: list[PolicyRule] = []
        ids: set[str] = set()
        for index, raw in enumerate(rules_raw):
            at = f"$.rules[{index}]"
            if not isinstance(raw, dict):
                raise PolicyError(f"{at}: expected object")
            _fields(raw, {"id", "effect", "capabilities", "tools", "filesystem", "process",
                          "network", "limits", "priority"}, at)
            rule_id = raw.get("id")
            effect = raw.get("effect")
            if not isinstance(rule_id, str) or not rule_id:
                raise PolicyError(f"{at}.id: expected non-empty string")
            if rule_id in ids:
                raise PolicyError(f"{at}.id: duplicate rule id {rule_id!r}")
            ids.add(rule_id)
            if effect not in {"allow", "deny"}:
                raise PolicyError(f"{at}.effect: expected allow or deny")
            caps = _strings(raw.get("capabilities", []), at + ".capabilities")
            tools = _strings(raw.get("tools", ["*"]), at + ".tools")
            process = _strings(raw.get("process", []), at + ".process")
            fs = _filesystem(raw.get("filesystem", []), at + ".filesystem")
            network = _network(raw.get("network", []), at + ".network")
            priority = raw.get("priority", 0)
            if not isinstance(priority, int) or isinstance(priority, bool):
                raise PolicyError(f"{at}.priority: expected integer")
            rules.append(
                PolicyRule(
                    rule_id, effect, tuple(sorted(set(caps))), tuple(sorted(set(tools))),
                    tuple(fs), tuple(sorted(set(process))), tuple(network),
                    ResourceLimits.parse(raw.get("limits", {}), at + ".limits"), priority,
                )
            )
        return cls(SCHEMA_VERSION, {k: defaults.get(k, "deny") for k in
                                    ("filesystem", "process", "network")}, limits, tuple(rules))

    @classmethod
    def load(cls, path: str | Path) -> Policy:
        try:
            return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
        except json.JSONDecodeError as exc:
            raise PolicyError(f"invalid JSON: {exc.msg} at line {exc.lineno}") from exc

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "defaults": self.defaults, "limits": asdict(self.limits),
                "rules": [{**asdict(rule), "limits": asdict(rule.limits)} for rule in self.rules]}


@dataclass(frozen=True)
class ExecutionRequest:
    tool: str
    capabilities: tuple[str, ...] = ()
    filesystem: tuple[dict[str, Any], ...] = ()
    process: tuple[str, ...] = ()
    network: tuple[dict[str, Any], ...] = ()
    limits: ResourceLimits = ResourceLimits()

    @classmethod
    def from_dict(cls, value: Any) -> ExecutionRequest:
        if not isinstance(value, dict):
            raise PolicyError("request: expected object")
        _fields(value, {"tool", "capabilities", "filesystem", "process", "network", "limits"},
                "request")
        tool = value.get("tool")
        if not isinstance(tool, str) or not tool:
            raise PolicyError("request.tool: expected non-empty string")
        return cls(tool, tuple(_strings(value.get("capabilities", []), "request.capabilities")),
                   tuple(_filesystem(value.get("filesystem", []), "request.filesystem")),
                   tuple(_strings(value.get("process", []), "request.process")),
                   tuple(_network(value.get("network", []), "request.network")),
                   ResourceLimits.parse(value.get("limits", {}), "request.limits"))


@dataclass(frozen=True)
class Decision:
    allowed: bool
    effect: str
    reason: str
    rule_id: str | None
    fingerprint: str
    limits: ResourceLimits
    explanation: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "limits": asdict(self.limits)}


def compile_policy(policy: Policy | dict[str, Any]) -> dict[str, Any]:
    """Normalize policy and fingerprint the byte-stable compiled representation."""
    source = policy if isinstance(policy, Policy) else Policy.from_dict(policy)
    ordered = sorted(source.rules, key=lambda rule: (-rule.priority, rule.id))
    body = {"schema_version": SCHEMA_VERSION, "defaults": source.defaults,
            "limits": asdict(source.limits),
            "rules": [{"id": r.id, "effect": r.effect, "priority": r.priority,
                       "capabilities": list(r.capabilities), "tools": list(r.tools),
                       "filesystem": list(r.filesystem), "process": list(r.process),
                       "network": list(r.network), "limits": asdict(r.limits)} for r in ordered]}
    fingerprint = hashlib.sha256(_canonical(body)).hexdigest()
    return {**body, "fingerprint": fingerprint}


def evaluate(
    policy: Policy | dict[str, Any], request: ExecutionRequest | dict[str, Any]
) -> Decision:
    source = policy if isinstance(policy, Policy) else Policy.from_dict(policy)
    req = request if isinstance(request, ExecutionRequest) else ExecutionRequest.from_dict(request)
    compiled = compile_policy(source)
    explanations: list[str] = []
    for rule in sorted(source.rules, key=lambda item: (-item.priority, item.id)):
        if req.tool not in rule.tools and "*" not in rule.tools:
            continue
        if not set(rule.capabilities).issubset(req.capabilities):
            explanations.append(f"{rule.id}: required capabilities are missing")
            continue
        reason = _grant_mismatch(rule, req)
        if reason:
            explanations.append(f"{rule.id}: {reason}")
            continue
        effective = source.limits.intersect(rule.limits).intersect(req.limits)
        violation = _limit_violation(req.limits, source.limits.intersect(rule.limits))
        if violation:
            explanations.append(f"{rule.id}: {violation}")
            continue
        allowed = rule.effect == "allow"
        explanations.append(f"{rule.id}: matched {rule.effect} rule at priority {rule.priority}")
        return Decision(allowed, rule.effect, "matched rule" if allowed else "explicit deny",
                        rule.id, compiled["fingerprint"], effective, tuple(explanations))
    explanations.append("default deny: no eligible rule matched")
    return Decision(False, "deny", "default deny", None, compiled["fingerprint"],
                    source.limits.intersect(req.limits), tuple(explanations))


def _limit_violation(request: ResourceLimits, maximum: ResourceLimits) -> str | None:
    for key, amount in asdict(request).items():
        cap = getattr(maximum, key)
        if amount is not None and cap is not None and amount > cap:
            return f"resource limit exceeded: {key} requested={amount} limit={cap}"
    return None


def _grant_mismatch(rule: PolicyRule, request: ExecutionRequest) -> str | None:
    for item in request.filesystem:
        if not any(grant["path"] == item["path"] and
                   (not item.get("read", False) or grant["read"]) and
                   (not item.get("write", False) or grant["write"]) for grant in rule.filesystem):
            return f"filesystem request is outside rule grants: {item['path']}"
    if not set(request.process).issubset(rule.process):
        return "process request exceeds rule grants"
    for item in request.network:
        if not any(grant["host"] == item["host"] and
                   set(item["ports"]).issubset(grant["ports"]) for grant in rule.network):
            return f"network request is outside rule grants: {item['host']}"
    return None


def _filesystem(value: Any, where: str) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise PolicyError(f"{where}: expected array")
    output = []
    for index, item in enumerate(value):
        at = f"{where}[{index}]"
        if not isinstance(item, dict):
            raise PolicyError(f"{at}: expected object")
        _fields(item, {"path", "read", "write"}, at)
        if not isinstance(item.get("path"), str) or not item["path"]:
            raise PolicyError(f"{at}.path: expected non-empty string")
        if any(not isinstance(item.get(key, False), bool) for key in ("read", "write")):
            raise PolicyError(f"{at}: read and write must be booleans")
        output.append({"path": item["path"], "read": item.get("read", False),
                       "write": item.get("write", False)})
    return sorted(output, key=lambda item: (item["path"], item["read"], item["write"]))


def _network(value: Any, where: str) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise PolicyError(f"{where}: expected array")
    output = []
    for index, item in enumerate(value):
        at = f"{where}[{index}]"
        if not isinstance(item, dict):
            raise PolicyError(f"{at}: expected object")
        _fields(item, {"host", "ports"}, at)
        host, ports = item.get("host"), item.get("ports", [])
        if not isinstance(host, str) or not host:
            raise PolicyError(f"{at}.host: expected non-empty hostname or CIDR")
        try:
            canonical_host = str(ipaddress.ip_network(host, strict=False))
        except ValueError:
            canonical_host = host.lower().rstrip(".")
        if not isinstance(ports, list) or any(not isinstance(port, int) or isinstance(port, bool)
                                               or not 1 <= port <= 65535 for port in ports):
            raise PolicyError(f"{at}.ports: expected ports from 1 through 65535")
        output.append({"host": canonical_host, "ports": sorted(set(ports))})
    return sorted(output, key=lambda item: (item["host"], item["ports"]))


def _strings(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise PolicyError(f"{where}: expected array of non-empty strings")
    return value


def _fields(value: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise PolicyError(f"{where}: unknown fields: {', '.join(unknown)}")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")
