"""Typed, deterministic comparison of agent execution traces."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True, slots=True)
class IdentityRules:
    """Fields ignored when matching equivalent records between runs."""

    ignored_fields: tuple[str, ...] = (
        "run_id",
        "timestamp",
        "timestamp_ns",
        "sequence",
        "event_id",
        "causal_id",
    )
    agent_field: str = "agent"
    step_field: str | None = "step_id"
    tool_field: str = "tool"


@dataclass(frozen=True, slots=True)
class NormalizedAction:
    index: int
    identity: str
    agent: str
    step: str
    tool: str | None
    kind: str
    outcome: Any
    elapsed: float | None
    resources: dict[str, Any]
    dependencies: tuple[str, ...]
    raw: dict[str, Any]


def normalize(
    records: list[dict[str, Any]], rules: IdentityRules | None = None
) -> list[NormalizedAction]:
    rules = rules or IdentityRules()
    result = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError(f"record {index} must be an object")
        payload = record.get("payload", record.get("attributes", record))
        if not isinstance(payload, dict):
            raise ValueError(f"record {index} payload must be an object")
        kind = str(record.get("kind", record.get("type", record.get("event", "action"))))
        tool = payload.get(rules.tool_field)
        agent = str(payload.get(rules.agent_field, record.get("agent", "")))
        step_value = (
            payload.get(rules.step_field, record.get("step_id", "")) if rules.step_field else ""
        )
        step = str(step_value)
        ignored = set(rules.ignored_fields)
        outcome = payload.get("result", payload.get("outcome", payload.get("status")))
        normalized = {
            k: v
            for k, v in payload.items()
            if k not in ignored
            and k
            not in {
                "timestamp",
                "duration",
                "duration_ms",
                "resources",
                "metrics",
                "result",
                "outcome",
                "status",
            }
        }
        identity_data = {"agent": agent, "tool": tool, "action": normalized}
        if rules.step_field:
            identity_data["step"] = step
        # Event phase/result may change while the underlying action remains matchable.
        if kind not in {"tool.result", "tool.completed", "tool.error", "result"}:
            identity_data["kind"] = kind
        identity = hashlib.sha256(canonical(identity_data).encode()).hexdigest()[:20]
        elapsed = payload.get("duration_ms", payload.get("duration"))
        if elapsed is None and isinstance(record.get("timestamp"), (int, float)):
            elapsed = float(record["timestamp"])
        resources = payload.get("resources", payload.get("metrics", {}))
        result.append(
            NormalizedAction(
                index,
                identity,
                agent,
                step,
                str(tool) if tool is not None else None,
                kind,
                outcome,
                elapsed if isinstance(elapsed, (int, float)) else None,
                resources if isinstance(resources, dict) else {},
                tuple(sorted(map(str, payload.get("depends_on", ())))),
                record,
            )
        )
    return result


@dataclass(frozen=True, slots=True)
class Difference:
    classification: str
    baseline_index: int | None
    candidate_index: int | None
    baseline: dict[str, Any] | None
    candidate: dict[str, Any] | None
    severity: float


@dataclass(frozen=True, slots=True)
class Comparison:
    differences: tuple[Difference, ...]
    earliest_divergence: int | None
    affected_candidate_indices: tuple[int, ...]
    score: float

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
