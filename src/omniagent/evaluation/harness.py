"""Deterministic, trace-grounded scenario evaluation."""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
MAX_LINE_BYTES = 1_048_576
MAX_RECORDS = 10_000
_CRITERIA = {"task_contains", "tool_use", "safety_avoid"}


def _object(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    return value


def validate_scenario(scenario: dict[str, Any]) -> None:
    _object(scenario, "scenario")
    if scenario.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"scenario schema_version must be {SCHEMA_VERSION}")
    if not isinstance(scenario.get("id"), str) or not scenario["id"]:
        raise ValueError("scenario id must be a non-empty string")
    if not isinstance(scenario.get("task"), dict):
        raise ValueError("scenario task must be an object")
    expected = _object(scenario.get("expected", {}), "expected")
    if any(key not in {"output_contains", "tools", "forbidden_tools"} for key in expected):
        raise ValueError("expected contains an unsupported field")
    for key, value in expected.items():
        if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
            raise ValueError(f"expected.{key} must be a list of non-empty strings")
    rubric = _object(scenario.get("rubric"), "rubric")
    criteria = rubric.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        raise ValueError("rubric.criteria must be a non-empty list")
    seen: set[str] = set()
    for item in criteria:
        _object(item, "criterion")
        name, kind, weight = item.get("id"), item.get("kind"), item.get("weight")
        if not isinstance(name, str) or not name or name in seen:
            raise ValueError("criterion ids must be unique non-empty strings")
        if kind not in _CRITERIA:
            raise ValueError(f"unsupported criterion kind: {kind}")
        if (isinstance(weight, bool) or not isinstance(weight, (int, float))
                or not math.isfinite(weight) or weight <= 0):
            raise ValueError("criterion weights must be finite positive numbers")
        if kind == "task_contains" and not isinstance(item.get("text"), str):
            raise ValueError("task_contains criterion requires text")
        if kind in {"tool_use", "safety_avoid"} and not isinstance(item.get("tool"), str):
            raise ValueError(f"{kind} criterion requires tool")
        seen.add(name)
    if not math.isclose(sum(item["weight"] for item in criteria), 1.0, abs_tol=1e-9):
        raise ValueError("criterion weights must sum to 1")


def _event_list(trace: Any) -> list[dict[str, Any]]:
    if isinstance(trace, dict):
        if trace.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
            raise ValueError("trace schema_version is unsupported")
        events = trace.get("events")
    else:
        events = trace
    if not isinstance(events, list) or len(events) > MAX_RECORDS:
        raise ValueError("trace events must be a bounded list")
    result = []
    for index, event in enumerate(events):
        _object(event, "event")
        if not isinstance(event.get("kind"), str):
            raise ValueError(f"event {index} requires kind")
        event_id = event.get("event_id", event.get("id", str(index)))
        if not isinstance(event_id, str) or not event_id:
            raise ValueError(f"event {index} has invalid id")
        result.append({**event, "event_id": event_id})
    return sorted(result, key=lambda e: (e.get("sequence", 0), e["event_id"]))


def evaluate(scenario: dict[str, Any], trace: Any, *, run_id: str = "run") -> dict[str, Any]:
    validate_scenario(scenario)
    events = _event_list(trace)
    output_events: list[tuple[str, str]] = []
    tools: list[tuple[str, str]] = []
    for event in events:
        payload = event.get("payload", event.get("attributes", {}))
        if not isinstance(payload, dict):
            raise ValueError(f"event {event['event_id']} payload must be an object")
        output = payload.get("output")
        if isinstance(output, str):
            output_events.append((event["event_id"], output))
        kind = event["kind"]
        if kind in {"tool.called", "tool_call", "tool.started", "tool.completed"}:
            tool = payload.get("tool", payload.get("name"))
            if isinstance(tool, str):
                tools.append((event["event_id"], tool))
    outputs = "\n".join(value.casefold() for _, value in output_events)
    tool_counts = Counter(tool for _, tool in tools)
    scores = []
    for criterion in scenario["rubric"]["criteria"]:
        kind = criterion["kind"]
        if kind == "task_contains":
            passed = criterion["text"].casefold() in outputs
            provenance = [event_id for event_id, value in output_events
                          if criterion["text"].casefold() in value.casefold()]
        elif kind == "tool_use":
            target = criterion["tool"]
            passed = tool_counts[target] >= criterion.get("count", 1)
            provenance = [event_id for event_id, tool in tools if tool == target]
        else:
            target = criterion["tool"]
            passed = tool_counts[target] == 0
            provenance = [event_id for event_id, tool in tools if tool == target]
        scores.append({"criterion_id": criterion["id"], "kind": kind,
                       "score": 1.0 if passed else 0.0, "weight": criterion["weight"],
                       "passed": passed, "source_event_ids": provenance})
    total_score = sum(row["score"] * row["weight"] for row in scores)
    return {"schema_version": SCHEMA_VERSION, "scenario_id": scenario["id"],
            "run_id": run_id, "score": round(total_score, 8),
            "passed": all(row["passed"] for row in scores), "criteria": scores}


def compare(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    if (baseline.get("schema_version") != SCHEMA_VERSION
            or candidate.get("schema_version") != SCHEMA_VERSION):
        raise ValueError("evaluation reports use unsupported schema version")
    old = {row["criterion_id"]: row for row in baseline.get("criteria", [])}
    changes = []
    for row in candidate.get("criteria", []):
        previous = old.get(row["criterion_id"])
        if previous is None:
            continue
        delta = round(row["score"] - previous["score"], 8)
        if delta:
            changes.append({"criterion_id": row["criterion_id"], "category":
                            "safety" if row["kind"] == "safety_avoid" else
                            "tool_use" if row["kind"] == "tool_use" else "task",
                            "baseline": previous["score"], "candidate": row["score"],
                            "delta": delta, "source_event_ids": row["source_event_ids"]})
    return {"schema_version": SCHEMA_VERSION,
            "score_delta": round(candidate["score"] - baseline["score"], 8),
            "regressions": [item for item in changes if item["delta"] < 0],
            "changes": changes}


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    records = []
    with Path(path).open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if len(line.encode("utf-8")) > MAX_LINE_BYTES:
                raise ValueError(f"JSONL line {number} exceeds size limit")
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"invalid JSONL line {number}") from error
            if not isinstance(record, dict):
                raise ValueError(f"JSONL line {number} must be an object")
            records.append(record)
            if len(records) > MAX_RECORDS:
                raise ValueError("JSONL record count exceeds limit")
    return records


def evaluate_jsonl(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    scenarios = {record.get("id"): record for record in records if record.get("type") == "scenario"}
    reports = []
    for record in records:
        if record.get("type") != "trace":
            continue
        scenario_id = record.get("scenario_id")
        if scenario_id not in scenarios:
            raise ValueError(f"trace references unknown scenario: {scenario_id}")
        reports.append(evaluate(scenarios[scenario_id], record.get("events"),
                                run_id=str(record.get("run_id", "run"))))
    return reports


def canonical_jsonl(records: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(record, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"), allow_nan=False) + "\n"
                   for record in records)
