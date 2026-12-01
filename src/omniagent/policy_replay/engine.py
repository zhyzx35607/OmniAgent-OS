"""Deterministic policy replay that evaluates data without invoking tools."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from omniagent.policy import Policy

SCHEMA_VERSION = 1
Outcome = Literal["allow", "deny", "require_review"]


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


@dataclass(frozen=True)
class DecisionRecord:
    decision_id: str
    policy_id: str
    policy_version: str
    inputs: dict[str, Any]
    recorded_outcome: Outcome

    @classmethod
    def from_dict(cls, value: Any) -> DecisionRecord:
        validate_record(value)
        return cls(value["decision_id"], value["policy_id"], value["policy_version"],
                   value["inputs"], value["recorded_outcome"])

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, **asdict(self)}


@dataclass(frozen=True)
class PolicySnapshot:
    policy_id: str
    policy_version: str
    policy: Policy

    @classmethod
    def from_dict(cls, value: Any) -> PolicySnapshot:
        if not isinstance(value, dict) or set(value) != {
            "schema_version", "policy_id", "policy_version", "policy"
        }:
            raise ValueError("policy snapshot requires schema_version, policy_id, "
                             "policy_version, and policy")
        if (not isinstance(value["schema_version"], int)
                or isinstance(value["schema_version"], bool)
                or value["schema_version"] != SCHEMA_VERSION):
            raise ValueError(f"policy snapshot schema_version must be {SCHEMA_VERSION}")
        _identifier(value["policy_id"], "policy_id")
        _identifier(value["policy_version"], "policy_version")
        if not isinstance(value["policy"], dict):
            raise ValueError("policy must be an object")
        _validate_policy(value["policy"])
        return cls(value["policy_id"], value["policy_version"], Policy.from_dict(value["policy"]))

    @classmethod
    def load(cls, path: str | Path) -> PolicySnapshot:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def _identifier(value: Any, field: str) -> None:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f"{field} must be a non-empty stable string")


def _validate_policy(value: dict[str, Any]) -> None:
    from omniagent.policy.engine import _filesystem, _network

    if set(value) - {"rules", "max_rules"} or not isinstance(value.get("rules"), list):
        raise ValueError("policy requires a rules array and optional max_rules")
    max_rules = value.get("max_rules", 1000)
    if not isinstance(max_rules, int) or isinstance(max_rules, bool) or max_rules < 1:
        raise ValueError("max_rules must be a positive integer")
    rule_fields = {"effect", "tools", "capabilities", "run_id", "resources", "reason",
                   "filesystem", "network", "context"}
    for rule in value["rules"]:
        if not isinstance(rule, dict) or set(rule) - rule_fields:
            raise ValueError("invalid rule fields")
        if rule.get("effect") not in ("allow", "deny", "grant", "require_review"):
            raise ValueError("rule effect must be allow, deny, grant, or require_review")
        for field in ("tools", "capabilities"):
            entries = rule.get(field, ["*"] if field == "tools" else [])
            if not isinstance(entries, list) or not all(isinstance(item, str) for item in entries):
                raise ValueError(f"rule {field} must be an array of strings")
        if ("run_id" in rule and rule["run_id"] is not None
                and not isinstance(rule["run_id"], str)):
            raise ValueError("rule run_id must be a string or null")
        if "reason" in rule and not isinstance(rule["reason"], str):
            raise ValueError("rule reason must be a string")
        if "context" in rule:
            context = rule["context"]
            if not isinstance(context, dict) or not all(
                isinstance(key, str) and isinstance(item, str) for key, item in context.items()
            ):
                raise ValueError("rule context must map strings to strings")
        _filesystem(rule.get("filesystem", []))
        _network(rule.get("network", []))


def validate_record(value: Any) -> None:
    fields = {"schema_version", "decision_id", "policy_id", "policy_version", "inputs",
              "recorded_outcome"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("decision record has missing or unknown fields")
    if (not isinstance(value["schema_version"], int)
            or isinstance(value["schema_version"], bool)
            or value["schema_version"] != SCHEMA_VERSION):
        raise ValueError(f"decision record schema_version must be {SCHEMA_VERSION}")
    for name in ("decision_id", "policy_id", "policy_version"):
        _identifier(value[name], name)
    if value["recorded_outcome"] not in ("allow", "deny", "require_review"):
        raise ValueError("recorded_outcome must be allow, deny, or require_review")
    inputs = value["inputs"]
    required = {"tool", "capabilities", "run_id"}
    allowed = required | {"resources", "filesystem", "network", "context"}
    if not isinstance(inputs, dict) or required - set(inputs) or set(inputs) - allowed:
        raise ValueError("inputs must contain tool, capabilities, and run_id with supported fields")
    if not isinstance(inputs["tool"], str) or not inputs["tool"]:
        raise ValueError("inputs.tool must be a non-empty string")
    if not isinstance(inputs["run_id"], str) or not inputs["run_id"]:
        raise ValueError("inputs.run_id must be a non-empty string")
    if not isinstance(inputs["capabilities"], list) or not all(
        isinstance(item, str) for item in inputs["capabilities"]
    ):
        raise ValueError("inputs.capabilities must be an array of strings")
    _canonical(inputs)
    _parse_inputs(inputs)


def _parse_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    from omniagent.policy import ResourceRequest
    from omniagent.policy.engine import _filesystem, _network

    resources = inputs.get("resources", {})
    if not isinstance(resources, dict) or set(resources) - {"cpu", "memory_mb", "timeout"}:
        raise ValueError("inputs.resources has unsupported fields")
    if any(not isinstance(value, (int, float)) or isinstance(value, bool)
           or not math.isfinite(value) or value < 0 for value in resources.values()):
        raise ValueError("inputs.resources values must be finite nonnegative numbers")
    filesystem = inputs.get("filesystem", [])
    network = inputs.get("network", [])
    context = inputs.get("context", {})
    filesystem_capabilities = _filesystem(filesystem)
    network_capabilities = _network(network)
    if not isinstance(context, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                for k, v in context.items()):
        raise ValueError("inputs.context must map strings to strings")
    return {
        "tool": inputs["tool"],
        "capabilities": set(inputs["capabilities"]),
        "run_id": inputs["run_id"],
        "resources": ResourceRequest(**resources),
        "filesystem": filesystem_capabilities,
        "network": network_capabilities,
        "context": context,
    }


def _evaluate(policy: Policy, inputs: dict[str, Any]) -> tuple[Outcome, int | None, str, list[str]]:
    parsed = _parse_inputs(inputs)
    for index, rule in enumerate(policy.rules):
        if parsed["tool"] not in rule.tools and "*" not in rule.tools:
            continue
        if rule.run_id is not None and rule.run_id != parsed["run_id"]:
            continue
        context_mismatch = any(parsed["context"].get(key) != value
                               for key, value in rule.context.items())
        if rule.context and context_mismatch:
            continue
        if rule.capabilities and not set(rule.capabilities).issubset(parsed["capabilities"]):
            continue
        from omniagent.policy.engine import _capabilities_match

        if not _capabilities_match(rule, parsed["filesystem"], parsed["network"]):
            continue
        request = asdict(parsed["resources"])
        if any(request[key] > limit for key, limit in rule.resources.items()):
            continue
        outcome: Outcome = rule.effect  # type: ignore[assignment]
        if outcome == "grant":
            outcome = "allow"
        return outcome, index, rule.reason, []
    return "deny", None, "no matching rule", []


def replay(records: list[DecisionRecord], snapshot: PolicySnapshot, *,
           allow_version_mismatch: bool = False) -> dict[str, Any]:
    results = []
    ids: set[str] = set()
    for record in records:
        if record.decision_id in ids:
            raise ValueError(f"duplicate decision_id: {record.decision_id}")
        ids.add(record.decision_id)
        wrong_id = record.policy_id != snapshot.policy_id
        wrong_version = record.policy_version != snapshot.policy_version
        if wrong_id or (wrong_version and not allow_version_mismatch):
            raise ValueError(f"policy-version mismatch for decision {record.decision_id}")
        outcome, index, reason, _ = _evaluate(snapshot.policy, record.inputs)
        results.append({
            "decision_id": record.decision_id,
            "recorded_outcome": record.recorded_outcome,
            "replayed_outcome": outcome,
            "matched_rule_index": index,
            "reason": reason,
        })
    results.sort(key=lambda item: item["decision_id"])
    return {"schema_version": SCHEMA_VERSION, "policy_id": snapshot.policy_id,
            "policy_version": snapshot.policy_version, "results": results}


def replay_diff(records: list[DecisionRecord], baseline: PolicySnapshot,
                candidate: PolicySnapshot) -> dict[str, Any]:
    if baseline.policy_id != candidate.policy_id:
        raise ValueError("baseline and candidate policy_id must match")
    base = {row["decision_id"]: row for row in replay(records, baseline)["results"]}
    changed = []
    for row in replay(records, candidate, allow_version_mismatch=True)["results"]:
        previous = base[row["decision_id"]]
        if previous["replayed_outcome"] != row["replayed_outcome"] or \
                previous["matched_rule_index"] != row["matched_rule_index"]:
            changed.append({"decision_id": row["decision_id"],
                            "before": {"outcome": previous["replayed_outcome"],
                                       "rule_index": previous["matched_rule_index"]},
                            "after": {"outcome": row["replayed_outcome"],
                                      "rule_index": row["matched_rule_index"]},
                            "changed_rules": {
                                "before": _rule_detail(baseline, previous["matched_rule_index"]),
                                "after": _rule_detail(candidate, row["matched_rule_index"]),
                            },
                            "relevant_input_fields": sorted(
                                _relevant_fields(baseline, previous["matched_rule_index"])
                                | _relevant_fields(candidate, row["matched_rule_index"])
                            )})
    return {"schema_version": SCHEMA_VERSION, "policy_id": candidate.policy_id,
            "baseline_version": baseline.policy_version,
            "candidate_version": candidate.policy_version, "changes": changed}


def _rule_detail(snapshot: PolicySnapshot, index: int | None) -> dict[str, Any] | None:
    if index is None:
        return None
    rule = snapshot.policy.rules[index]
    rule_data = asdict(rule)
    rule_id = hashlib.sha256(_canonical(rule_data).encode()).hexdigest()
    return {"rule_id": rule_id, "index": index, "rule": rule_data}


def _relevant_fields(snapshot: PolicySnapshot, index: int | None) -> set[str]:
    if index is None:
        return {"tool", "capabilities", "run_id", "resources", "filesystem", "network", "context"}
    rule = snapshot.policy.rules[index]
    field_map = {"tools": "tool", "capabilities": "capabilities", "run_id": "run_id",
                 "resources": "resources", "filesystem": "filesystem", "network": "network",
                 "context": "context"}
    return {field_map[name] for name, value in asdict(rule).items()
            if name in field_map and value}


def load_jsonl(path: str | Path) -> list[DecisionRecord]:
    records = []
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(DecisionRecord.from_dict(json.loads(line)))
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid decision record on line {line_number}: {exc}") from exc
    return records


def stable_json(report: dict[str, Any]) -> str:
    return _canonical(report) + "\n"
