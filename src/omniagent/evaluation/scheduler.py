"""Budgeted, deterministic evaluation scheduling and paired comparisons."""

from __future__ import annotations

import json
import math
import statistics
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1


@dataclass(frozen=True)
class EvaluationCase:
    id: str
    task: dict[str, Any]
    token_estimate: int = 0
    time_estimate_ms: int = 0
    expected: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ResourceBudget:
    max_tokens: int
    max_time_ms: int
    max_concurrency: int

    def __post_init__(self) -> None:
        if min(self.max_tokens, self.max_time_ms, self.max_concurrency) < 0:
            raise ValueError("budget limits must be non-negative")
        if self.max_concurrency == 0:
            raise ValueError("max_concurrency must be positive")


@dataclass(frozen=True)
class EvaluationOutcome:
    passed: bool
    score: float = 0.0
    tokens: int = 0
    duration_ms: int = 0
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EvaluationRun:
    run_id: str
    variant: str
    outcomes: tuple[dict[str, Any], ...]
    budget: dict[str, int]
    used_tokens: int
    used_time_ms: int


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    records = []
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"invalid JSONL on line {line_number}") from error
        if not isinstance(record, dict) or record.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(f"line {line_number} must be a version {SCHEMA_VERSION} object")
        records.append(record)
    return records


def write_jsonl(path: str | Path, records: list[dict[str, Any]]) -> None:
    with Path(path).open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")


def load_cases(path: str | Path) -> list[EvaluationCase]:
    cases = []
    seen = set()
    for record in read_jsonl(path):
        if record.get("type") != "case":
            raise ValueError("input JSONL records must have type 'case'")
        case_id = record.get("id")
        task = record.get("task")
        tokens, duration = record.get("token_estimate", 0), record.get("time_estimate_ms", 0)
        if not isinstance(case_id, str) or not case_id or case_id in seen:
            raise ValueError("case ids must be unique non-empty strings")
        if not isinstance(task, dict) or any(type(value) is not int or value < 0
                                             for value in (tokens, duration)):
            raise ValueError(f"invalid task or resource estimate in case {case_id}")
        expected = record.get("expected", {})
        if not isinstance(expected, dict):
            raise ValueError(f"expected must be an object in case {case_id}")
        cases.append(EvaluationCase(case_id, task, tokens, duration, expected))
        seen.add(case_id)
    if not cases:
        raise ValueError("case JSONL must contain at least one case")
    return cases


def _outcome(value: Any) -> EvaluationOutcome:
    if isinstance(value, EvaluationOutcome):
        result = value
    elif isinstance(value, dict):
        result = EvaluationOutcome(bool(value.get("passed", False)),
                                   float(value.get("score", 0)), int(value.get("tokens", 0)),
                                   int(value.get("duration_ms", 0)), value.get("details", {}))
    else:
        raise ValueError("case runner must return EvaluationOutcome or an object")
    if (not math.isfinite(result.score) or result.tokens < 0 or result.duration_ms < 0
            or not isinstance(result.details, dict)):
        raise ValueError("outcome has invalid score, resource use, or details")
    return result


def run_cases(cases: list[EvaluationCase], runner: Callable[[EvaluationCase], Any], *,
              variant: str, budget: ResourceBudget, run_id: str = "run",
              cancel: threading.Event | None = None) -> EvaluationRun:
    """Schedule in source order, reserve estimates before dispatch, collect in source order."""
    cancellation = cancel or threading.Event()
    admitted: list[EvaluationCase] = []
    rows: dict[str, dict[str, Any]] = {}
    reserved_tokens = reserved_time = 0
    for case in cases:
        reason = None
        if cancellation.is_set():
            reason = "cancelled"
        elif case.token_estimate + reserved_tokens > budget.max_tokens:
            reason = "token_budget"
        elif case.time_estimate_ms + reserved_time > budget.max_time_ms:
            reason = "time_budget"
        if reason:
            rows[case.id] = {"case_id": case.id, "status": "skipped", "reason": reason}
        else:
            admitted.append(case)
            reserved_tokens += case.token_estimate
            reserved_time += case.time_estimate_ms

    results: dict[str, EvaluationOutcome] = {}
    with ThreadPoolExecutor(max_workers=budget.max_concurrency) as pool:
        futures = {pool.submit(runner, case): case for case in admitted}
        for future in as_completed(futures):
            case = futures[future]
            if cancellation.is_set():
                future.cancel()
            try:
                results[case.id] = _outcome(future.result())
            except Exception as error:
                rows[case.id] = {"case_id": case.id, "status": "error",
                                 "error": f"{type(error).__name__}: {error}"}
    used_tokens = used_time = 0
    for case in admitted:
        if case.id not in results:
            rows.setdefault(case.id, {"case_id": case.id, "status": "skipped",
                                      "reason": "cancelled"})
            continue
        outcome = results[case.id]
        used_tokens += outcome.tokens
        used_time += outcome.duration_ms
        rows[case.id] = {"case_id": case.id, "status": "completed", **asdict(outcome)}
    return EvaluationRun(run_id, variant, tuple(rows[case.id] for case in cases),
                         asdict(budget), used_tokens, used_time)


def _mean_interval(values: list[float]) -> dict[str, float | int | None]:
    count = len(values)
    mean = statistics.mean(values) if count else 0.0
    margin = 1.96 * statistics.stdev(values) / math.sqrt(count) if count > 1 else 0.0
    return {"n": count, "mean": round(mean, 8), "ci95_low": round(mean - margin, 8),
            "ci95_high": round(mean + margin, 8)}


def compare_paired(current: EvaluationRun | dict[str, Any],
                   baseline: EvaluationRun | dict[str, Any]) -> dict[str, Any]:
    current_dict = asdict(current) if isinstance(current, EvaluationRun) else current
    baseline_dict = asdict(baseline) if isinstance(baseline, EvaluationRun) else baseline
    old = {item["case_id"]: item for item in baseline_dict["outcomes"]
           if item.get("status") == "completed"}
    deltas = []
    attribution = []
    for item in current_dict["outcomes"]:
        previous = old.get(item["case_id"])
        if item.get("status") != "completed" or previous is None:
            continue
        delta = float(item["score"]) - float(previous["score"])
        deltas.append(delta)
        if previous["passed"] and not item["passed"] or delta < 0:
            attribution.append({"case_id": item["case_id"], "baseline_score": previous["score"],
                                "current_score": item["score"], "delta": round(delta, 8),
                                "task_regression": bool(previous["passed"] and not item["passed"])})
    return {"schema_version": SCHEMA_VERSION, "paired_cases": len(deltas),
            "score_delta": _mean_interval(deltas), "regressions": attribution}


def run_record(run: EvaluationRun) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "type": "run", **asdict(run)}
