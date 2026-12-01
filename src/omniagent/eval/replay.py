"""Deterministic evaluation of recorded OmniAgent run traces."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

CASE_VERSION = 1
RESULT_VERSION = 1
METRICS = {"passed", "tool_calls", "latency_ms", "input_tokens", "output_tokens", "total_tokens"}


def validate_case(case: dict[str, Any]) -> None:
    if case.get("schema_version") != CASE_VERSION:
        raise ValueError(f"case schema_version must be {CASE_VERSION}")
    if not isinstance(case.get("id"), str) or not case["id"]:
        raise ValueError("case id must be a non-empty string")
    if not isinstance(case.get("task"), dict):
        raise ValueError("case task must be an object")
    expected = case.get("expected", {})
    if not isinstance(expected, dict):
        raise ValueError("case expected must be an object")
    for field in ("contains", "tools"):
        if field in expected and (not isinstance(expected[field], list) or
                                  not all(isinstance(value, str) for value in expected[field])):
            raise ValueError(f"expected.{field} must be a list of strings")
    metrics = case.get("metrics", {})
    if not isinstance(metrics, dict) or set(metrics) - METRICS:
        raise ValueError("case metrics contains an unsupported metric")
    for name, value in metrics.items():
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value)):
            raise ValueError(f"metric threshold for {name} must be finite numeric")
    provenance = case.get("provenance", {})
    if not isinstance(provenance, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                   for k, v in provenance.items()):
        raise ValueError("case provenance must map strings to strings")


def load_cases(path: str | Path) -> list[dict[str, Any]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = raw.get("cases") if isinstance(raw, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError("case corpus must contain a non-empty cases list")
    ids: set[str] = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("each case must be an object")
        validate_case(case)
        if case["id"] in ids:
            raise ValueError(f"duplicate case id: {case['id']}")
        ids.add(case["id"])
    return cases


def _events(trace: Any) -> list[dict[str, Any]]:
    if isinstance(trace, list):
        events = trace
    elif isinstance(trace, dict):
        events = trace.get("events", [])
    else:
        events = []
    if not isinstance(events, list) or not all(isinstance(event, dict) for event in events):
        raise ValueError("trace events must be a list of objects")
    return sorted(events, key=lambda event: (event.get("sequence", 0), event.get("timestamp", 0)))


def evaluate_case(case: dict[str, Any], trace: Any, trace_id: str) -> dict[str, Any]:
    validate_case(case)
    events = _events(trace)
    start_times = [float(event["timestamp"]) for event in events if "timestamp" in event]
    end_times = [float(event.get("end_time", event["timestamp"])) for event in events
                 if "timestamp" in event]
    if any(not math.isfinite(value) for value in start_times + end_times):
        raise ValueError("trace timestamps must be finite")
    duration = max(0.0, max(end_times, default=0.0) - min(start_times, default=0.0)) * 1000
    output_parts = []
    tools = []
    input_tokens = output_tokens = 0
    for event in events:
        payload = event.get("payload", event)
        if not isinstance(payload, dict):
            continue
        output = payload.get("output")
        if isinstance(output, str):
            output_parts.append(output)
        if event.get("kind") in {"tool.called", "tool_call", "tool.started"}:
            tools.append(str(payload.get("tool", payload.get("name", ""))))
        elif "tool_calls" in payload and isinstance(payload["tool_calls"], list):
            for call in payload["tool_calls"]:
                tools.append(str(call.get("tool", call.get("name", ""))) if isinstance(call, dict)
                             else str(call))
        input_tokens += int(payload.get("input_tokens", 0))
        output_tokens += int(payload.get("output_tokens", 0))
    expected = case.get("expected", {})
    text = "\n".join(output_parts).casefold()
    required_text = expected.get("contains", [])
    required_tools = expected.get("tools", [])
    passed = all(value.casefold() in text for value in required_text) and all(
        tools.count(tool) >= required_tools.count(tool) for tool in set(required_tools)
    )
    metrics = {"passed": int(passed), "tool_calls": len(tools), "latency_ms": round(duration, 3),
               "input_tokens": input_tokens, "output_tokens": output_tokens,
               "total_tokens": input_tokens + output_tokens}
    return {"schema_version": RESULT_VERSION, "case_id": case["id"], "trace_id": trace_id,
            "metrics": metrics, "passed": passed,
            "provenance": {"trace_id": trace_id, **case.get("provenance", {})}}


def evaluate_corpus(cases_path: str | Path, traces_path: str | Path) -> dict[str, Any]:
    cases = load_cases(cases_path)
    raw = json.loads(Path(traces_path).read_text(encoding="utf-8"))
    traces = raw.get("traces", raw) if isinstance(raw, dict) else raw
    if not isinstance(traces, dict):
        raise ValueError("trace corpus must map trace ids to event lists")
    results = []
    for case in cases:
        trace_id = str(case.get("trace_id", case["id"]))
        if trace_id not in traces:
            raise ValueError(f"missing trace {trace_id} for case {case['id']}")
        results.append(evaluate_case(case, traces[trace_id], trace_id))
    return {"schema_version": RESULT_VERSION, "suite": str(raw.get("name", "trace-corpus"))
            if isinstance(raw, dict) else "trace-corpus", "results": results,
            "passed": sum(result["passed"] for result in results), "total": len(results)}


def compare_runs(current: dict[str, Any], baseline: dict[str, Any],
                 thresholds: dict[str, float] | None = None) -> dict[str, Any]:
    if (current.get("schema_version") != RESULT_VERSION
            or baseline.get("schema_version") != RESULT_VERSION):
        raise ValueError(f"run results must use schema_version {RESULT_VERSION}")
    limits = thresholds or {}
    old = {result["case_id"]: result for result in baseline.get("results", [])}
    diagnostics = []
    for result in current.get("results", []):
        previous = old.get(result["case_id"])
        if previous is None:
            diagnostics.append({"case_id": result["case_id"], "kind": "new_case"})
            continue
        if previous["passed"] and not result["passed"]:
            diagnostics.append({"case_id": result["case_id"], "kind": "task_regression"})
        for metric, limit in sorted(limits.items()):
            if metric not in METRICS or metric == "passed":
                raise ValueError(f"unsupported threshold metric: {metric}")
            delta = result["metrics"][metric] - previous["metrics"][metric]
            if delta > limit:
                diagnostics.append({"case_id": result["case_id"], "kind": "threshold_exceeded",
                                    "metric": metric, "baseline": previous["metrics"][metric],
                                    "current": result["metrics"][metric], "delta": round(delta, 3),
                                    "threshold": limit})
    for case_id in sorted(set(old) - {item["case_id"] for item in current.get("results", [])}):
        diagnostics.append({"case_id": case_id, "kind": "missing_case"})
    return {"schema_version": RESULT_VERSION, "regressed": bool(diagnostics),
            "diagnostics": diagnostics}


def load_json(path: str | Path) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("JSON document root must be an object")
    return value
