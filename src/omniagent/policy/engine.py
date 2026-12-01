"""Small bounded policy evaluator. Earlier matching rules take precedence."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

Effect = Literal["allow", "deny", "grant"]


@dataclass(frozen=True)
class ResourceRequest:
    cpu: float = 0
    memory_mb: int = 0
    timeout: float = 0


@dataclass(frozen=True)
class PolicyRule:
    effect: Effect
    tools: tuple[str, ...] = ("*",)
    capabilities: tuple[str, ...] = ()
    run_id: str | None = None
    resources: dict[str, float] = field(default_factory=dict)
    reason: str = ""


@dataclass(frozen=True)
class Policy:
    rules: tuple[PolicyRule, ...]
    max_rules: int = 1000

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Policy:
        if set(data) - {"rules", "max_rules"} or not isinstance(data.get("rules"), list):
            raise ValueError("policy requires a rules array and optional max_rules")
        max_rules = data.get("max_rules", 1000)
        if not isinstance(max_rules, int) or max_rules < 1:
            raise ValueError("max_rules must be a positive integer")
        rules = []
        for raw in data["rules"]:
            if not isinstance(raw, dict) or set(raw) - {
                "effect", "tools", "capabilities", "run_id", "resources", "reason"
            }:
                raise ValueError("invalid rule fields")
            effect = raw.get("effect")
            if effect not in ("allow", "deny", "grant"):
                raise ValueError("effect must be allow, deny, or grant")
            tools, caps = raw.get("tools", ["*"]), raw.get("capabilities", [])
            resources = raw.get("resources", {})
            if (not isinstance(tools, list) or not all(isinstance(x, str) for x in tools)
                    or not isinstance(caps, list) or not all(isinstance(x, str) for x in caps)
                    or not isinstance(resources, dict)):
                raise ValueError("tools, capabilities, and resources have invalid types")
            if any(not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0
                   for v in resources.values()):
                raise ValueError("resource limits must be nonnegative numbers")
            rules.append(PolicyRule(effect, tuple(tools), tuple(caps), raw.get("run_id"),
                                    resources, str(raw.get("reason", ""))))
        if len(rules) > max_rules:
            raise ValueError("policy exceeds max_rules")
        return cls(tuple(rules), max_rules)

    @classmethod
    def load(cls, path: str | Path) -> Policy:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("policy document must be an object")
        return cls.from_dict(data)

    def to_dict(self) -> dict[str, Any]:
        return {"max_rules": self.max_rules, "rules": [asdict(rule) for rule in self.rules]}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    effect: str
    rule_index: int | None
    reason: str
    trace: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate(
    policy: Policy,
    *,
    tool: str,
    capabilities: set[str],
    run_id: str,
    resources: ResourceRequest | None = None,
    max_evaluations: int = 1000,
) -> Decision:
    """Evaluate rules in order; unmatched requests are denied."""
    resources = resources or ResourceRequest()
    trace = []
    for index, rule in enumerate(policy.rules[:max_evaluations]):
        if tool not in rule.tools and "*" not in rule.tools:
            continue
        if rule.run_id is not None and rule.run_id != run_id:
            continue
        if rule.capabilities and not set(rule.capabilities).issubset(capabilities):
            trace.append(f"rule {index}: missing required capabilities")
            continue
        requested = asdict(resources)
        exceeded = [key for key, limit in rule.resources.items()
                    if key in requested and requested[key] > limit]
        if exceeded:
            trace.append(f"rule {index}: resource limit exceeded: {','.join(sorted(exceeded))}")
            continue
        allowed = rule.effect in ("allow", "grant")
        trace.append(f"rule {index}: {rule.effect}" + (f" ({rule.reason})" if rule.reason else ""))
        return Decision(allowed, rule.effect, index, rule.reason or f"matched {rule.effect} rule",
                        tuple(trace))
    if len(policy.rules) > max_evaluations:
        trace.append("evaluation bound reached")
    return Decision(False, "deny", None, "no matching allow rule", tuple(trace))
