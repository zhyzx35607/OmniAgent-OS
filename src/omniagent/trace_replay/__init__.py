"""Deterministic, side-effect-free orchestration trace replay."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from .engine import DivergenceReport, ReplayDriver, compare_events
from .model import TRACE_VERSION, TraceEvent, canonical_json, dump_jsonl, load_jsonl


def load_trace(path: str | Path) -> list[TraceEvent]:
    return load_jsonl(Path(path).read_text(encoding="utf-8"))


def load_events(path: str | Path) -> list[TraceEvent]:
    """CLI-friendly alias for loading a JSONL trace."""
    return load_trace(path)


def replay_trace(
    events: Iterable[TraceEvent],
    *,
    seed: int = 0,
    execute: Callable[[ReplayDriver], Iterable[TraceEvent]] | None = None,
    context: int = 2,
) -> dict[str, Any]:
    """Replay through an optional orchestration callback and return a JSON-ready report.

    Without a callback, decisions in the input are treated as replay observations. Applications
    that can execute orchestration should provide ``execute`` so altered decisions are diagnosed.
    """
    materialized = tuple(events)
    driver = ReplayDriver(materialized, seed=seed)
    expected = [event for event in materialized if event.kind == "decision"]
    if execute is None:
        actual = expected
        # A self-describing trace may carry both the recorded replay decision and
        # the expected decision from its oracle/baseline.
        baseline = [
            TraceEvent(
                event.run_id,
                event.step_id,
                event.causal_id,
                event.kind,
                {"decision": event.payload["expected_decision"]},
                event.sequence,
            )
            if "expected_decision" in event.payload
            else event
            for event in expected
        ]
        observed = [
            TraceEvent(
                event.run_id,
                event.step_id,
                event.causal_id,
                event.kind,
                {"decision": event.payload.get("decision")},
                event.sequence,
            )
            for event in actual
        ]
        report = compare_events(baseline, observed, context=context)
    else:
        actual = list(execute(driver))
        report = compare_events(expected, actual, context=context)
    result = report.as_dict()
    result["run_id"] = materialized[0].run_id if materialized else None
    result["decision_count"] = len(expected)
    return result


def replay(events: Iterable[TraceEvent], **kwargs: Any) -> dict[str, Any]:
    return replay_trace(events, **kwargs)


__all__ = [
    "TRACE_VERSION",
    "TraceEvent",
    "ReplayDriver",
    "DivergenceReport",
    "compare_events",
    "canonical_json",
    "load_jsonl",
    "dump_jsonl",
    "load_trace",
    "load_events",
    "replay_trace",
    "replay",
]
