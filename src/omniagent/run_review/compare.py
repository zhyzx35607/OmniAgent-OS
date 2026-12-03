"""Read completed graph traces and their run-review manifests."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omniagent.trace_graph import TraceEvent, latency_decomposition, load_jsonl, validate_trace


@dataclass(frozen=True)
class Artifact:
    name: str
    path: str
    text: str
    event_id: str


@dataclass(frozen=True)
class RunReview:
    run_id: str
    source: str
    events: tuple[TraceEvent, ...]
    answer: str | None
    answer_event_id: str | None
    artifacts: tuple[Artifact, ...]
    measurements: dict[str, int | float]
    elapsed_ns: int


_MEASUREMENTS = ("input_tokens", "output_tokens", "total_tokens", "cost_usd")


def _manifest_paths(source: str | Path) -> tuple[Path, Path]:
    path = Path(source)
    manifest_path = path / "run.json" if path.is_dir() else path
    if not manifest_path.is_file():
        raise ValueError(f"{path}: expected a run directory containing run.json")
    return manifest_path.parent.resolve(), manifest_path


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}: invalid JSON: {error.msg}") from error
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return value


def _safe_file(root: Path, value: Any, label: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty relative path")
    relative = Path(value)
    if relative.is_absolute():
        raise ValueError(f"{label} must be relative to the run directory")
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"{label} must stay inside the run directory")
    if not path.is_file():
        raise ValueError(f"{label} does not exist: {value}")
    return path


def _event_reference(value: Any, event_ids: set[str], label: str) -> str:
    if not isinstance(value, str) or value not in event_ids:
        raise ValueError(f"{label} must reference an event in the run trace")
    return value


def _load_artifacts(value: Any, root: Path, event_ids: set[str]) -> tuple[Artifact, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ValueError("artifacts must be an array")
    artifacts: list[Artifact] = []
    names: set[str] = set()
    for index, item in enumerate(value):
        label = f"artifacts[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} must be an object")
        name, relative_path = item.get("name"), item.get("path")
        if not isinstance(name, str) or not name:
            raise ValueError(f"{label}.name must be a non-empty string")
        if name in names:
            raise ValueError(f"artifact names must be unique: {name!r}")
        names.add(name)
        path = _safe_file(root, relative_path, f"{label}.path")
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise ValueError(f"{label}.path must point to a UTF-8 text artifact") from error
        event_id = _event_reference(item.get("event_id"), event_ids, f"{label}.event_id")
        artifacts.append(Artifact(name, str(relative_path), text, event_id))
    return tuple(artifacts)


def _load_measurements(value: Any) -> dict[str, int | float]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("measurements must be an object")
    measurements: dict[str, int | float] = {}
    for name in _MEASUREMENTS:
        measurement = value.get(name)
        if measurement is None:
            continue
        if (
            isinstance(measurement, bool)
            or not isinstance(measurement, (int, float))
            or not math.isfinite(measurement)
            or measurement < 0
        ):
            raise ValueError(f"measurements.{name} must be a finite non-negative number")
        measurements[name] = measurement
    return measurements


def load_run(source: str | Path) -> RunReview:
    """Load a run bundle and validate its completed trace through trace_graph's API.

    ``source`` is either a run directory containing ``run.json`` or the path to that
    manifest. The manifest points to a trace JSONL file and links answer/artifact data
    to event IDs from that graph.
    """
    root, manifest_path = _manifest_paths(source)
    manifest = _read_json(manifest_path)
    run_id = manifest.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError(f"{manifest_path}: run_id must be a non-empty string")
    trace_path = _safe_file(root, manifest.get("trace", "trace.jsonl"), "trace")
    try:
        events = load_jsonl(trace_path.read_text(encoding="utf-8"))
        validate_trace(events)
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ValueError(f"{trace_path}: invalid completed trace: {error}") from error
    if {event.run_id for event in events} != {run_id}:
        raise ValueError(f"{manifest_path}: run_id does not match its trace")
    event_ids = {event.event_id for event in events}

    answer = manifest.get("final_answer")
    answer_text: str | None = None
    answer_event_id: str | None = None
    if answer is not None:
        if not isinstance(answer, dict) or not isinstance(answer.get("text"), str):
            raise ValueError("final_answer must contain a text field")
        answer_text = answer["text"]
        answer_event_id = _event_reference(
            answer.get("event_id"), event_ids, "final_answer.event_id"
        )

    elapsed_ns = latency_decomposition(events).run_elapsed_ns
    return RunReview(
        run_id=run_id,
        source=str(manifest_path),
        events=tuple(sorted(events, key=lambda event: event.sequence)),
        answer=answer_text,
        answer_event_id=answer_event_id,
        artifacts=_load_artifacts(manifest.get("artifacts", []), root, event_ids),
        measurements=_load_measurements(manifest.get("measurements")),
        elapsed_ns=elapsed_ns,
    )


def compare_runs(run_a: RunReview, run_b: RunReview) -> dict[str, Any]:
    """Return the small set of comparison facts used by the terminal summary."""
    artifacts_a = {artifact.name: artifact.text for artifact in run_a.artifacts}
    artifacts_b = {artifact.name: artifact.text for artifact in run_b.artifacts}
    changed_artifacts = sorted(
        name
        for name in artifacts_a.keys() | artifacts_b.keys()
        if artifacts_a.get(name) != artifacts_b.get(name)
    )
    return {
        "answer_changed": run_a.answer != run_b.answer,
        "changed_artifacts": changed_artifacts,
        "elapsed_delta_ns": run_b.elapsed_ns - run_a.elapsed_ns,
        "measurement_deltas": {
            name: run_b.measurements[name] - run_a.measurements[name]
            for name in _MEASUREMENTS
            if name in run_a.measurements and name in run_b.measurements
        },
    }
