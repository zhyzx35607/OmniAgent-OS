"""Versioned policy replay schemas, runner, and structural divergence reports."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Protocol

COMPATIBILITY_VERSION = 1
MAX_EVENTS = 10_000
MAX_LINE_BYTES = 1_048_576
MAX_DOCUMENT_BYTES = 16_777_216
MAX_DEPTH = 32
KINDS = {"route", "retry", "delegate"}


class ReplayError(ValueError):
    """Malformed or incompatible replay data."""


class Policy(Protocol):
    """Pure policy interface: receives recorded state and config, emits a decision."""

    def decide(self, kind: str, state: dict[str, Any], config: dict[str, Any]) -> Any: ...


def _bounded(value: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise ReplayError("document exceeds maximum nesting depth")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 1024:
                raise ReplayError("object keys must be bounded strings")
            _bounded(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > MAX_EVENTS:
            raise ReplayError("array exceeds maximum length")
        for item in value:
            _bounded(item, depth + 1)
    elif isinstance(value, str) and len(value.encode("utf-8")) > MAX_LINE_BYTES:
        raise ReplayError("string exceeds maximum size")
    elif not (value is None or isinstance(value, str | int | float | bool)):
        raise ReplayError("unsupported JSON value")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise ReplayError(f"{field} must be a non-empty string of at most 128 characters")
    return value


def validate_document(events: list[Any]) -> list[dict[str, Any]]:
    if not isinstance(events, list) or not events or len(events) > MAX_EVENTS:
        raise ReplayError(f"replay must contain 1..{MAX_EVENTS} events")
    for event in events:
        _bounded(event)
        if not isinstance(event, dict):
            raise ReplayError("each event must be an object")
    header = events[0]
    if header.get("type") != "header":
        raise ReplayError("first event must be a header")
    version = header.get("schema_version")
    if version != COMPATIBILITY_VERSION:
        raise ReplayError(f"unsupported replay schema_version {version!r}; supported version is "
                          f"{COMPATIBILITY_VERSION}")
    if set(header) != {"type", "schema_version", "replay_id", "config"}:
        raise ReplayError("header requires type, schema_version, replay_id, and config only")
    _identifier(header["replay_id"], "replay_id")
    if not isinstance(header["config"], dict):
        raise ReplayError("header config must be an object")
    ids: set[str] = set()
    for index, event in enumerate(events[1:], 1):
        if event.get("type") != "decision":
            raise ReplayError(f"event {index}: expected decision event")
        if set(event) != {"type", "decision_id", "kind", "state", "expected"}:
            raise ReplayError(f"event {index}: decision requires decision_id, kind, state, "
                              "expected")
        event_id = _identifier(event["decision_id"], f"event {index} decision_id")
        if event_id in ids:
            raise ReplayError(f"event {index}: duplicate decision_id {event_id!r}")
        ids.add(event_id)
        if event["kind"] not in KINDS:
            raise ReplayError(f"event {index}: unsupported decision kind {event['kind']!r}")
        if not isinstance(event["state"], dict):
            raise ReplayError(f"event {index}: state must be an object")
        if "expected" not in event:
            raise ReplayError(f"event {index}: expected decision is required")
    return events


def load_jsonl(source: str | Path) -> list[dict[str, Any]]:
    path = Path(source)
    if path.stat().st_size > MAX_DOCUMENT_BYTES:
        raise ReplayError(f"input exceeds maximum size of {MAX_DOCUMENT_BYTES} bytes")
    events = []
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if len(line.encode("utf-8")) > MAX_LINE_BYTES:
                raise ReplayError(f"line {line_number} exceeds maximum size")
            if not line.strip():
                continue
            try:
                value = json.loads(line, parse_constant=lambda item: (_ for _ in ()).throw(
                    ReplayError(f"invalid JSON constant {item}")))
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise ReplayError(f"invalid JSON on line {line_number}") from error
            events.append(value)
            if len(events) > MAX_EVENTS:
                raise ReplayError(f"input exceeds maximum of {MAX_EVENTS} events")
    return validate_document(events)


def replay(events: list[dict[str, Any]], policy: Policy) -> dict[str, Any]:
    events = validate_document(events)
    config = events[0]["config"]
    outputs = []
    first = None
    for event in events[1:]:
        actual = policy.decide(event["kind"], event["state"], config)
        expected = event["expected"]
        mismatch = _diff(expected, actual)
        item = {"decision_id": event["decision_id"], "kind": event["kind"],
                "expected": expected, "actual": actual, "divergence": mismatch}
        outputs.append(item)
        if mismatch and first is None:
            first = {"decision_id": event["decision_id"], "kind": event["kind"],
                     "fields": mismatch,
                     "state_id": event["state"].get("state_id"),
                     "config_id": config.get("config_id")}
    report = {"schema_version": COMPATIBILITY_VERSION,
              "replay_id": events[0]["replay_id"], "policy_id": _policy_id(policy),
              "decisions": outputs, "first_divergence": first}
    report["report_id"] = hashlib.sha256(_canonical(report)).hexdigest()
    return report


def _policy_id(policy: Policy) -> str:
    name = getattr(policy, "policy_id", None)
    if isinstance(name, str) and name:
        return name
    cls = type(policy)
    return f"{cls.__module__}.{cls.__qualname__}"


def _diff(expected: Any, actual: Any, prefix: str = "decision") -> list[dict[str, Any]]:
    if isinstance(expected, dict) and isinstance(actual, dict):
        result = []
        for key in sorted(expected.keys() | actual.keys()):
            field = f"{prefix}.{key}"
            if key not in expected:
                result.append({"field": field, "expected": "<missing>", "actual": actual[key]})
            elif key not in actual:
                result.append({"field": field, "expected": expected[key], "actual": "<missing>"})
            else:
                result.extend(_diff(expected[key], actual[key], field))
        return result
    if isinstance(expected, list) and isinstance(actual, list):
        if expected == actual:
            return []
    elif type(expected) is type(actual) and expected == actual:
        return []
    return [{"field": prefix, "expected": expected, "actual": actual}]


def compare(events: list[dict[str, Any]], baseline: Policy, candidate: Policy) -> dict[str, Any]:
    left, right = replay(events, baseline), replay(events, candidate)
    divergences = []
    for before, after in zip(left["decisions"], right["decisions"], strict=True):
        delta = _diff(before["actual"], after["actual"])
        if delta:
            divergences.append({"decision_id": before["decision_id"], "kind": before["kind"],
                                "fields": delta})
    return {"schema_version": COMPATIBILITY_VERSION, "replay_id": left["replay_id"],
            "baseline_policy_id": left["policy_id"], "candidate_policy_id": right["policy_id"],
            "baseline_report_id": left["report_id"], "candidate_report_id": right["report_id"],
            "first_divergence": divergences[0] if divergences else None,
            "divergences": divergences}


class RecordedPolicy:
    """Replay the recorded outcome verbatim; useful as an identity baseline."""

    policy_id = "recorded"

    def decide(self, kind: str, state: dict[str, Any], config: dict[str, Any]) -> Any:
        return state["recorded_decision"]


class ThresholdRoutePolicy:
    """Example pure routing policy for comparing configuration revisions."""

    def __init__(self, threshold: int, policy_id: str | None = None):
        if isinstance(threshold, bool) or not isinstance(threshold, int):
            raise ValueError("threshold must be an integer")
        self.threshold = threshold
        self.policy_id = policy_id or f"threshold-route-{threshold}"

    def decide(self, kind: str, state: dict[str, Any], config: dict[str, Any]) -> Any:
        if kind == "route":
            route = config.get("route", {})
            threshold = route.get("threshold", self.threshold)
            return {"target": route.get("preferred", "fast") if state.get("load", 0) < threshold
                    else route.get("fallback", "safe")}
        return state.get("recorded_decision")
