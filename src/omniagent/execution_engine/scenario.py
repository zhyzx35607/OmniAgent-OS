"""Run deterministic execution-engine scenarios and emit canonical JSONL."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from .engine import ExecutionEngine
from .model import FailurePolicy, TaskGraph, TaskSpec, TaskState


def _scenario_object(lines: list[str]) -> dict[str, Any]:
    """Parse either a single scenario document or a JSONL header followed by tasks."""
    records: list[dict[str, Any]] = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"invalid JSON on line {number}") from error
        if not isinstance(record, dict):
            raise ValueError(f"scenario record on line {number} must be an object")
        records.append(record)
    if not records:
        raise ValueError("scenario input is empty")
    if len(records) == 1 and "tasks" in records[0]:
        value = records[0]
        if value.get("type") == "scenario":
            value = {key: item for key, item in value.items() if key != "type"}
        if "graph" in value:
            graph = value["graph"]
            if not isinstance(graph, dict):
                raise ValueError("scenario graph must be an object")
            return {**value, **graph, "graph": graph}
        return value

    header = records[0]
    if header.get("type") != "scenario":
        raise ValueError("JSONL scenario must start with a scenario header")
    tasks = []
    for number, record in enumerate(records[1:], 2):
        if record.get("type") != "task":
            raise ValueError(f"record on line {number} must have type 'task'")
        tasks.append(
            {key: value for key, value in record.items() if key not in {"type", "version"}}
        )
    return {**header, "tasks": tasks}


def run_scenario(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Execute a scenario document and return ordered, versioned event records.

    Task payloads may contain ``fail_attempts`` (inject a failure on that many
    initial attempts), ``always_fail`` (inject failure every time), or ``result``.
    The handler yields once to asyncio so concurrently dispatched tasks have a
    reproducible opportunity to overlap without relying on wall-clock sleeps.
    """
    if not isinstance(spec, dict):
        raise ValueError("scenario must be an object")
    graph_value = spec.get("graph", spec)
    if not isinstance(graph_value, dict):
        raise ValueError("scenario graph must be an object")
    if "schema_version" not in graph_value:
        graph_value = {
            "schema_version": 1,
            "id": graph_value.get("id", spec.get("id", "scenario")),
            "tasks": graph_value.get("tasks", []),
        }
    graph = TaskGraph.from_dict(graph_value)
    seed = spec.get("seed", 0)
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("scenario seed must be an integer")
    concurrency = spec.get("max_concurrency", 4)
    if type(concurrency) is not int or concurrency < 1:
        raise ValueError("max_concurrency must be a positive integer")
    capabilities = spec.get("capabilities", [])
    if not isinstance(capabilities, list) or not all(
        isinstance(item, str) and item for item in capabilities
    ):
        raise ValueError("capabilities must be a list of non-empty strings")
    failure_policy = FailurePolicy(spec.get("failure_policy", FailurePolicy.CONTINUE.value))
    header = {
        "version": 1,
        "type": "scenario",
        "seed": seed,
        "graph_id": graph.graph_id,
        "max_concurrency": concurrency,
    }
    events: list[dict[str, Any]] = [header]
    active: set[str] = set()

    def emit(event: dict[str, Any]) -> None:
        # The scheduler records transitions. Add an explicit dispatch decision
        # so JSONL consumers need not infer scheduling from state changes.
        if event.get("state") == TaskState.RUNNING.value:
            chosen = event["task_id"]
            eligible = []
            states = {item.get("task_id"): item.get("state") for item in events
                      if item.get("type") == "transition"}
            states[chosen] = TaskState.RUNNING.value
            for task in graph.tasks:
                if task.task_id == chosen or states.get(task.task_id) not in {
                    None,
                    "pending",
                    "ready",
                }:
                    continue
                if all(states.get(dep) == TaskState.SUCCEEDED.value for dep in task.depends_on):
                    eligible.append(task.task_id)
            eligible.append(chosen)
            eligible.sort()
            events.append({
                "version": 1,
                "type": "scheduling_decision",
                "task_id": chosen,
                "eligible": eligible,
                "active_before_dispatch": sorted(active),
                "available_slots": max(0, concurrency - len(active)),
            })
            active.add(chosen)
        elif event.get("state") is not None:
            active.discard(event.get("task_id"))
        events.append({"version": 1, **event})

    attempts: dict[str, int] = {}

    async def handler(task: TaskSpec) -> Any:
        await asyncio.sleep(0)
        count = attempts.get(task.task_id, 0) + 1
        attempts[task.task_id] = count
        payload = task.payload
        fail_attempts = payload.get("fail_attempts", 0)
        if (
            isinstance(fail_attempts, bool)
            or not isinstance(fail_attempts, int)
            or fail_attempts < 0
        ):
            raise ValueError(f"task {task.task_id}: fail_attempts must be a non-negative integer")
        if payload.get("always_fail") or count <= fail_attempts:
            raise RuntimeError(str(payload.get("error", "injected_failure")))
        return payload.get("result", {"task_id": task.task_id, "seed": seed})

    engine = ExecutionEngine(
        graph,
        handler,
        max_concurrency=concurrency,
        failure_policy=failure_policy,
        capabilities=frozenset(capabilities),
        event_sink=emit,
    )
    report = asyncio.run(engine.run(deadline_seconds=spec.get("deadline_seconds")))
    events.append({
        "version": 1,
        "type": "summary",
        "status": report["status"],
        "summary": report["summary"],
        "outcomes": report["outcomes"],
    })
    return events


def render_jsonl(spec: dict[str, Any]) -> str:
    """Return canonical compact JSONL for a scenario document."""
    return "".join(
        json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
        for event in run_scenario(spec)
    )


def run_jsonl(path: str | Path) -> str:
    """Load a JSON or JSONL scenario file and return its result JSONL."""
    source = Path(path)
    scenario = _scenario_object(source.read_text(encoding="utf-8").splitlines())
    return render_jsonl(scenario)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path, help="JSON or JSONL scenario document")
    args = parser.parse_args()
    print(run_jsonl(args.scenario), end="")


if __name__ == "__main__":
    main()
