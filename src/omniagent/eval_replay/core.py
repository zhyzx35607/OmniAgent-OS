"""Versioned scenario loading, fixture adapters, and semantic comparison."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
MAX_SCENARIO_BYTES = 1_048_576
MAX_CALLS = 10_000


class FixtureError(ValueError):
    """A malformed scenario or a boundary call that does not match fixtures."""


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def load_scenario(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    try:
        raw = source.read_bytes()
        if len(raw) > MAX_SCENARIO_BYTES:
            raise FixtureError(f"{source}: scenario exceeds {MAX_SCENARIO_BYTES} bytes")
        value = json.loads(raw)
        validate_scenario(value)
    except FixtureError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise FixtureError(f"{source}: invalid scenario: {error}") from error
    value["_source"] = str(source)
    return value


def validate_scenario(scenario: Any) -> None:
    if not isinstance(scenario, dict):
        raise FixtureError("scenario must be an object")
    if scenario.get("schema_version") != SCHEMA_VERSION:
        raise FixtureError(f"schema_version must be {SCHEMA_VERSION}")
    if not isinstance(scenario.get("id"), str) or not scenario["id"]:
        raise FixtureError("id must be a non-empty string")
    calls = scenario.get("calls")
    if not isinstance(calls, list) or len(calls) > MAX_CALLS:
        raise FixtureError("calls must be a bounded list")
    for index, call in enumerate(calls):
        if not isinstance(call, dict) or call.get("boundary") not in {"model", "tool"}:
            raise FixtureError(f"calls[{index}] requires boundary model or tool")
        if "request" not in call or "response" not in call:
            raise FixtureError(f"calls[{index}] requires request and response")
    expected = scenario.get("expected")
    if not isinstance(expected, dict) or not isinstance(expected.get("events"), list):
        raise FixtureError("expected.events must be a list")
    if not isinstance(expected.get("output"), str):
        raise FixtureError("expected.output must be a string")
    if expected.get("termination") not in {"completed", "failed", "limit"}:
        raise FixtureError("expected.termination must be completed, failed, or limit")
    limits = scenario.get("limits", {})
    if (not isinstance(limits, dict) or isinstance(limits.get("max_calls", MAX_CALLS), bool)
            or not isinstance(limits.get("max_calls", MAX_CALLS), int)
            or not 0 <= limits.get("max_calls", MAX_CALLS) <= MAX_CALLS):
        raise FixtureError("limits.max_calls must be an integer from 0 to 10000")


class FixtureAdapter:
    """Ordered, exact-request fixture adapter for one external boundary."""

    def __init__(self, boundary: str, calls: list[dict[str, Any]]) -> None:
        self.boundary = boundary
        self.calls = [call for call in calls if call["boundary"] == boundary]
        self.position = 0

    def invoke(self, request: Any) -> Any:
        if self.position >= len(self.calls):
            raise FixtureError(
                f"unmatched {self.boundary} call at index {self.position}: no fixture"
            )
        fixture = self.calls[self.position]
        if _canonical(request) != _canonical(fixture["request"]):
            raise FixtureError(
                f"unmatched {self.boundary} call at fixture index {self.position}: request mismatch"
            )
        self.position += 1
        return fixture["response"]

    def finish(self) -> None:
        if self.position != len(self.calls):
            raise FixtureError(
                f"unused {self.boundary} fixture at index {self.position}"
            )


def _diff(path: str, expected: Any, actual: Any) -> list[dict[str, Any]]:
    if isinstance(expected, dict) and isinstance(actual, dict):
        differences = []
        for key in sorted(expected.keys() | actual.keys()):
            child = f"{path}.{key}"
            if key not in expected or key not in actual:
                differences.append({"path": child, "expected": expected.get(key),
                                    "actual": actual.get(key)})
            else:
                differences.extend(_diff(child, expected[key], actual[key]))
        return differences
    if isinstance(expected, list) and isinstance(actual, list):
        differences = []
        for index in range(max(len(expected), len(actual))):
            child = f"{path}[{index}]"
            if index >= len(expected) or index >= len(actual):
                differences.append({"path": child,
                                    "expected": expected[index] if index < len(expected) else None,
                                    "actual": actual[index] if index < len(actual) else None})
            else:
                differences.extend(_diff(child, expected[index], actual[index]))
        return differences
    if type(expected) is not type(actual) or expected != actual:
        return [{"path": path, "expected": expected, "actual": actual}]
    return []


def replay_scenario(scenario: dict[str, Any]) -> dict[str, Any]:
    """Replay recorded boundary calls and compare outputs and ordered events."""
    validate_scenario(scenario)
    calls = scenario["calls"]
    limit = scenario.get("limits", {}).get("max_calls", MAX_CALLS)
    model = FixtureAdapter("model", calls)
    tool = FixtureAdapter("tool", calls)
    events: list[dict[str, Any]] = []
    output = ""
    termination = "completed"
    for index, call in enumerate(calls):
        if index >= limit:
            termination = "limit"
            break
        adapter = model if call["boundary"] == "model" else tool
        response = adapter.invoke(call["request"])
        event = {"sequence": index, "boundary": call["boundary"],
                 "request": call["request"], "response": response}
        events.append(event)
        if call["boundary"] == "model" and isinstance(response, dict):
            text = response.get("output")
            if isinstance(text, str):
                output += text
            if response.get("termination") in {"failed", "limit"}:
                termination = response["termination"]
                break
    if termination == "completed":
        model.finish()
        tool.finish()
    expected = scenario["expected"]
    fields = (("output", expected["output"], output),
              ("events", expected["events"], events),
              ("termination", expected["termination"], termination))
    mismatches = [difference for name, old, new in fields
                  for difference in _diff(f"expected.{name}", old, new)]
    return {"scenario_id": scenario["id"], "status": "pass" if not mismatches else "mismatch",
            "mismatches": mismatches}
