"""Persist, replay, and compare task-graph runs using the standard execution engine."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..artifact_store import ArtifactRef, FileArtifactStore
from ..execution_engine import ExecutionEngine, TaskGraph, TaskSpec, TaskState
from ..task_recipes import redact_credentials

SCHEMA_VERSION = 1
_RUN_ID = re.compile(r"^[0-9a-f]{32}$")
_OPERATIONS = {"copy", "prefix", "append", "write_file"}
_RUN_LOCKS: dict[str, threading.RLock] = {}
_RUN_LOCKS_GUARD = threading.Lock()
_WORKFLOW_OUTPUT_DIRECTORY = Path("workflow-output")


def canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("run replay data must be finite JSON") from error


def _read_workflow(path: str | Path) -> tuple[dict[str, Any], TaskGraph, int]:
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid workflow JSON: {error}") from error
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise ValueError("workflow must be a schema_version 1 object")
    if not isinstance(document.get("tasks"), list):
        raise ValueError("workflow tasks must be a list")
    graph = TaskGraph.from_dict({
        "schema_version": document["schema_version"],
        "id": document.get("id"),
        "tasks": document["tasks"],
    })
    if not graph.tasks:
        raise ValueError("workflow must contain at least one task")
    concurrency = document.get("max_concurrency", 1)
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
        raise ValueError("max_concurrency must be a positive integer")
    _validate_operations(graph.tasks)
    return document, graph, concurrency


def _validate_operations(tasks: tuple[TaskSpec, ...]) -> None:
    task_by_id = {task.task_id: task for task in tasks}
    for task in tasks:
        condition = task.payload.get("condition")
        if "condition" in task.payload:
            if (not isinstance(condition, dict)
                    or set(condition) != {"task", "state"}
                    or not isinstance(condition.get("task"), str)
                    or condition.get("state") not in ("succeeded", "failed")):
                raise ValueError(
                    f"task {task.task_id}: condition must name a task and a "
                    "succeeded or failed state"
                )
            source_id = condition["task"]
            if source_id not in task_by_id:
                raise ValueError(
                    f"task {task.task_id}: condition references unknown task {source_id!r}"
                )
            if source_id not in task.depends_on:
                raise ValueError(
                    f"task {task.task_id}: condition task {source_id!r} must be a direct dependency"
                )
        step_type = task.payload.get("type")
        if step_type in {"approval", "human_input"}:
            prompt = task.payload.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                raise ValueError(f"task {task.task_id}: {step_type} prompt must be non-empty text")
            if step_type == "human_input":
                default_from_previous = task.payload.get("default_from_previous", False)
                if not isinstance(default_from_previous, bool):
                    raise ValueError(
                        f"task {task.task_id}: default_from_previous must be a boolean"
                    )
            continue
        operation = task.payload.get("operation")
        if not isinstance(operation, str) or operation not in _OPERATIONS:
            raise ValueError(
                f"task {task.task_id}: operation must be one of {', '.join(sorted(_OPERATIONS))}"
            )
        if operation == "copy" and "input" not in task.payload:
            raise ValueError(f"task {task.task_id}: copy requires an input")
        if operation == "prefix" and not isinstance(task.payload.get("prefix", ""), str):
            raise ValueError(f"task {task.task_id}: prefix must be text")
        if operation == "append" and not isinstance(task.payload.get("suffix", ""), str):
            raise ValueError(f"task {task.task_id}: suffix must be text")
        if operation == "write_file":
            _validate_output_filename(task.task_id, task.payload.get("filename"))


def _validate_output_filename(task_id: str, filename: Any) -> str:
    if (
        not isinstance(filename, str)
        or not filename.strip()
        or filename in {".", ".."}
        or Path(filename).name != filename
        or "/" in filename
        or "\\" in filename
    ):
        raise ValueError(f"task {task_id}: filename must be a simple file name")
    return filename


def _write_workflow_file(
    output_directory: str | Path | None,
    run_id: str | None,
    task_id: str,
    filename: str,
    content: str,
) -> str:
    safe_filename = _validate_output_filename(task_id, filename)
    if run_id is None or not _RUN_ID.fullmatch(run_id):
        raise ValueError("workflow file output requires a valid run id")
    root = Path(output_directory or _WORKFLOW_OUTPUT_DIRECTORY).expanduser().resolve()
    target_directory = root / run_id
    target_directory.mkdir(parents=True, exist_ok=True)
    target = target_directory / safe_filename
    target.write_text(content, encoding="utf-8")
    return str(target)


def _begin_execution_attempt(
    task_id: str,
    timeline: list[dict[str, Any]],
    attempts_by_task: dict[str, int],
    order: list[int],
    lock: threading.Lock,
) -> tuple[dict[str, Any], int]:
    with lock:
        attempts_by_task[task_id] = attempts_by_task.get(task_id, 0) + 1
        entry = {
            "step_id": task_id,
            "step_started_at": datetime.now(UTC).isoformat(timespec="microseconds"),
            "start_order": order[0],
            "attempt": attempts_by_task[task_id],
        }
        order[0] += 1
        timeline.append(entry)
        return entry, time.monotonic_ns()


def _finish_execution_attempt(entry: dict[str, Any], started_ns: int) -> None:
    entry["duration_ms"] = (time.monotonic_ns() - started_ns) / 1_000_000


def _append_execution_timeline(
    previous: list[dict[str, Any]] | None,
    current: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Append newly observed attempts without inventing data for legacy runs."""
    old_entries = [dict(entry) for entry in (previous or []) if isinstance(entry, dict)]
    new_entries = [dict(entry) for entry in (current or []) if isinstance(entry, dict)]
    next_order = max(
        (entry["start_order"] for entry in old_entries
         if type(entry.get("start_order")) is int),
        default=0,
    ) + 1
    prior_attempts: dict[str, int] = {}
    for entry in old_entries:
        step_id = entry.get("step_id")
        attempt = entry.get("attempt")
        if isinstance(step_id, str) and type(attempt) is int:
            prior_attempts[step_id] = max(prior_attempts.get(step_id, 0), attempt)
    for offset, entry in enumerate(new_entries):
        entry["start_order"] = next_order + offset
        step_id = entry.get("step_id")
        attempt = entry.get("attempt")
        if isinstance(step_id, str) and type(attempt) is int:
            entry["attempt"] = prior_attempts.get(step_id, 0) + attempt
    return [*old_entries, *new_entries]


class _ExecutionTimelineRecorder:
    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []
        self._attempts_by_task: dict[str, int] = {}
        self._order = [1]
        self._active: dict[str, tuple[dict[str, Any], int]] = {}
        self._lock = threading.RLock()

    def observe(self, event: dict[str, Any]) -> None:
        if event.get("type") != "transition":
            return
        task_id = event.get("task_id")
        if not isinstance(task_id, str):
            return
        state = event.get("state")
        with self._lock:
            if state == TaskState.RUNNING.value:
                entry, started_ns = _begin_execution_attempt(
                    task_id,
                    self.entries,
                    self._attempts_by_task,
                    self._order,
                    self._lock,
                )
                self._active[task_id] = (entry, started_ns)
                return
            active = self._active.pop(task_id, None)
            if active is None:
                return
            entry, started_ns = active
            _finish_execution_attempt(entry, started_ns)
            entry["status"] = (
                "failed" if event.get("decision") == "retry" else state
            )


def _run_graph(
    graph: TaskGraph,
    concurrency: int,
    *,
    cached: dict[str, Any] | None = None,
    cached_states: dict[str, str] | None = None,
    execute_steps: set[str] | None = None,
    awaiting_step: str | None = None,
    awaiting_status: str = "awaiting_approval",
    on_step: Callable[[dict[str, Any]], None] | None = None,
    timeline_recorder: _ExecutionTimelineRecorder | None = None,
    run_id: str | None = None,
    output_directory: str | Path | None = None,
    pause_at_gate: bool = False,
) -> dict[str, Any]:
    prior = cached or {}
    prior_states = cached_states or {}
    selected = ({task.task_id for task in graph.tasks}
                if execute_steps is None else execute_steps)
    task_by_id = {task.task_id: task for task in graph.tasks}
    unknown = selected - task_by_id.keys()
    if unknown:
        raise ValueError(f"execution selection contains unknown step {sorted(unknown)[0]!r}")
    for task_id in selected:
        missing = set(task_by_id[task_id].depends_on) - selected - prior.keys()
        condition = task_by_id[task_id].payload.get("condition")
        if (condition and prior_states.get(condition["task"]) == condition["state"]):
            missing.discard(condition["task"])
        if missing:
            raise ValueError(
                f"execution selection is missing dependency {sorted(missing)[0]!r} "
                f"for step {task_id!r}"
            )
    if any(task_by_id[task_id].payload.get("condition") for task_id in selected):
        return _run_conditional_graph(
            graph,
            concurrency,
            prior=prior,
            prior_states=prior_states,
            selected=selected,
            awaiting_step=awaiting_step,
            awaiting_status=awaiting_status,
            on_step=on_step,
            timeline_recorder=timeline_recorder,
            run_id=run_id,
            output_directory=output_directory,
            pause_at_gate=pause_at_gate,
        )
    execution_tasks = tuple(
        TaskSpec(
            task.task_id,
            tuple(dependency for dependency in task.depends_on if dependency in selected),
            task.required_capabilities,
            task.deadline_seconds,
            task.max_attempts,
            task.payload,
        )
        for task in graph.tasks if task.task_id in selected
    )
    execution_graph = TaskGraph(
        graph.graph_id, execution_tasks, graph.schema_version, graph.max_tasks
    )
    engine_holder: dict[str, ExecutionEngine] = {}
    duration_ns = {task.task_id: 0 for task in graph.tasks}

    def run_task(task: TaskSpec) -> Any:
        if task.task_id not in selected:
            return prior[task.task_id]
        started_ns = time.monotonic_ns()
        try:
            dependencies = {
                dependency: (
                    engine_holder["engine"].outcomes[dependency].result
                    if dependency in selected else prior[dependency]
                )
                for dependency in task_by_id[task.task_id].depends_on
            }
            payload = dict(task.payload)
            if payload.get("type") == "approval":
                if not dependencies:
                    return payload.get("input")
                if len(dependencies) == 1:
                    return next(iter(dependencies.values()))
                return dependencies
            if payload.get("type") == "human_input":
                if "input" in payload:
                    return payload["input"]
                if payload.get("default_from_previous") and dependencies:
                    return _dependency_text(dependencies)
                return ""
            operation = payload["operation"]
            if operation == "copy":
                return payload["input"]
            if operation == "prefix":
                value = payload.get("input")
                if value is None and "input" not in payload:
                    value = _dependency_text(dependencies)
                return payload.get("prefix", "") + _display_value(value)
            if operation == "append":
                value = payload.get("input")
                if value is None and "input" not in payload:
                    value = _dependency_text(dependencies)
                return _display_value(value) + payload.get("suffix", "")
            if operation == "write_file":
                value = payload.get("input")
                if value is None and "input" not in payload:
                    value = _dependency_text(dependencies)
                content = _display_value(value)
                output_path = _write_workflow_file(
                    output_directory,
                    run_id,
                    task.task_id,
                    payload["filename"],
                    content,
                )
                return {"filename": payload["filename"], "path": output_path, "content": content}
            raise ValueError(f"task {task.task_id}: unsupported operation {operation!r}")
        finally:
            duration_ns[task.task_id] += time.monotonic_ns() - started_ns

    def emit_progress(event: dict[str, Any]) -> None:
        if timeline_recorder is not None:
            timeline_recorder.observe(event)
        if on_step is not None and event.get("type") == "transition":
            outcome = engine_holder["engine"].outcomes[event["task_id"]]
            on_step(outcome.to_dict())

    engine = ExecutionEngine(
        execution_graph, run_task, max_concurrency=concurrency, event_sink=emit_progress
    )
    engine_holder["engine"] = engine
    execution_outcomes = asyncio.run(engine.run())
    execution_by_id = {row["task_id"]: row for row in execution_outcomes["outcomes"]}
    outcomes_by_id = {}
    for task_id in graph.topological_order():
        if task_id in execution_by_id:
            outcomes_by_id[task_id] = execution_by_id[task_id]
        elif task_id in prior:
            outcomes_by_id[task_id] = {
                "task_id": task_id, "state": "succeeded", "attempts": 0,
                "result": prior[task_id], "error": None,
            }
        else:
            outcomes_by_id[task_id] = {
                "task_id": task_id, "state": "pending", "attempts": 0,
                "result": None, "error": None,
            }
    if (awaiting_step is not None
            and outcomes_by_id[awaiting_step]["state"] == TaskState.SUCCEEDED.value):
        outcomes_by_id[awaiting_step]["state"] = awaiting_status
    else:
        awaiting_step = None
    rows = [outcomes_by_id[task_id] for task_id in graph.topological_order()]
    states = [row["state"] for row in rows]
    status = (
        awaiting_status if awaiting_step is not None
        else "failed" if any(state in {TaskState.FAILED.value, TaskState.TIMED_OUT.value}
                             for state in states)
        else "cancelled" if TaskState.CANCELLED.value in states
        else "succeeded"
    )
    summary = {state.value: states.count(state.value) for state in TaskState}
    summary["awaiting_approval"] = states.count("awaiting_approval")
    summary["awaiting_input"] = states.count("awaiting_input")
    outcomes = {
        "schema_version": 1,
        "graph_id": graph.graph_id,
        "outcomes": rows,
        "events": execution_outcomes["events"],
        "status": status,
        "summary": summary,
    }
    outcomes["duration_ms_by_task"] = {
        task_id: elapsed_ns / 1_000_000
        for task_id, elapsed_ns in duration_ns.items()
        if task_id in selected
    }
    return outcomes


def _run_conditional_graph(
    graph: TaskGraph,
    concurrency: int,
    *,
    prior: dict[str, Any],
    prior_states: dict[str, str],
    selected: set[str],
    awaiting_step: str | None,
    awaiting_status: str,
    on_step: Callable[[dict[str, Any]], None] | None,
    timeline_recorder: _ExecutionTimelineRecorder | None,
    run_id: str | None,
    output_directory: str | Path | None,
    pause_at_gate: bool,
) -> dict[str, Any]:
    """Run condition-bearing graphs in readiness waves so conditions see final outcomes."""
    task_by_id = {task.task_id: task for task in graph.tasks}
    rows: dict[str, dict[str, Any]] = {}
    for task_id in graph.topological_order():
        if task_id in prior or task_id in prior_states:
            rows[task_id] = {
                "task_id": task_id,
                "state": prior_states.get(task_id, "succeeded"),
                "attempts": 0,
                "result": prior.get(task_id),
                "error": None,
            }
        else:
            rows[task_id] = {
                "task_id": task_id,
                "state": "pending" if task_id in selected else "pending",
                "attempts": 0, "result": None, "error": None,
            }

    events: list[dict[str, Any]] = []
    duration_ns = {task_id: 0 for task_id in graph.topological_order()}
    condition_results: dict[str, dict[str, Any]] = {}
    selected_branches: list[str] = []

    while True:
        ready = [
            task_id for task_id in graph.topological_order()
            if task_id in selected
            and rows[task_id]["state"] == "pending"
            and all(rows[dependency]["state"] not in {"pending", "ready", "running"}
                    for dependency in task_by_id[task_id].depends_on)
        ]
        if not ready:
            break

        runnable: list[str] = []
        for task_id in ready:
            task = task_by_id[task_id]
            condition = task.payload.get("condition")
            failed_dependency = None
            if condition:
                source_id = condition["task"]
                actual = rows[source_id]["state"]
                matched = actual == condition["state"]
                condition_results[task_id] = {
                    "step_id": task_id,
                    "task_id": source_id,
                    "expected_state": condition["state"],
                    "actual_state": actual,
                    "matched": matched,
                }
                if not matched:
                    rows[task_id]["state"] = "skipped"
                    continue
                selected_branches.append(task_id)
                failed_dependency = source_id if condition["state"] == "failed" else None
            if any(rows[dependency]["state"] != "succeeded"
                   and dependency != failed_dependency
                   for dependency in task.depends_on):
                rows[task_id]["state"] = "skipped"
                continue
            runnable.append(task_id)

        if not runnable:
            continue

        if pause_at_gate:
            gate_step = next(
                (task_id for task_id in graph.topological_order()
                 if task_id in runnable
                 and task_by_id[task_id].payload.get("type") in {"approval", "human_input"}),
                None,
            )
            if gate_step is not None:
                awaiting_step = gate_step
                awaiting_status = (
                    "awaiting_input"
                    if task_by_id[gate_step].payload.get("type") == "human_input"
                    else "awaiting_approval"
                )
                runnable = [gate_step]

        specs = tuple(
            TaskSpec(
                task_id,
                (),
                task_by_id[task_id].required_capabilities,
                task_by_id[task_id].deadline_seconds,
                task_by_id[task_id].max_attempts,
                task_by_id[task_id].payload,
            )
            for task_id in runnable
        )
        wave_graph = TaskGraph(graph.graph_id, specs, graph.schema_version, graph.max_tasks)
        engine_holder: dict[str, ExecutionEngine] = {}

        def run_task(spec: TaskSpec) -> Any:
            started_ns = time.monotonic_ns()
            try:
                task = task_by_id[spec.task_id]
                dependencies = {
                    dependency: rows[dependency].get("result")
                    for dependency in task.depends_on
                    if rows[dependency]["state"] == "succeeded"
                }
                payload = dict(task.payload)
                if payload.get("type") == "approval":
                    if not dependencies:
                        return payload.get("input")
                    if len(dependencies) == 1:
                        return next(iter(dependencies.values()))
                    return dependencies
                if payload.get("type") == "human_input":
                    if "input" in payload:
                        return payload["input"]
                    if payload.get("default_from_previous") and dependencies:
                        return _dependency_text(dependencies)
                    return ""
                operation = payload["operation"]
                if operation == "copy":
                    return payload["input"]
                if operation == "prefix":
                    value = payload.get("input")
                    if value is None and "input" not in payload:
                        value = _dependency_text(dependencies)
                    return payload.get("prefix", "") + _display_value(value)
                if operation == "append":
                    value = payload.get("input")
                    if value is None and "input" not in payload:
                        value = _dependency_text(dependencies)
                    return _display_value(value) + payload.get("suffix", "")
                if operation == "write_file":
                    value = payload.get("input")
                    if value is None and "input" not in payload:
                        value = _dependency_text(dependencies)
                    content = _display_value(value)
                    output_path = _write_workflow_file(
                        output_directory,
                        run_id,
                        task.task_id,
                        payload["filename"],
                        content,
                    )
                    return {"filename": payload["filename"], "path": output_path,
                            "content": content}
                raise ValueError(f"task {task.task_id}: unsupported operation {operation!r}")
            finally:
                duration_ns[spec.task_id] += time.monotonic_ns() - started_ns

        def emit_progress(
            event: dict[str, Any], current_engine: dict[str, ExecutionEngine] = engine_holder
        ) -> None:
            events.append(event)
            if timeline_recorder is not None:
                timeline_recorder.observe(event)
            if on_step is not None and event.get("type") == "transition":
                outcome = current_engine["engine"].outcomes[event["task_id"]]
                on_step(outcome.to_dict())

        engine = ExecutionEngine(
            wave_graph, run_task, max_concurrency=concurrency, event_sink=emit_progress
        )
        engine_holder["engine"] = engine
        wave_result = asyncio.run(engine.run())
        for row in wave_result["outcomes"]:
            rows[row["task_id"]] = row
        if awaiting_step is not None:
            break

    if awaiting_step is None:
        for task_id in selected:
            if rows[task_id]["state"] == "pending":
                rows[task_id]["state"] = "skipped"
    if awaiting_step is not None and rows[awaiting_step]["state"] == TaskState.SUCCEEDED.value:
        rows[awaiting_step]["state"] = awaiting_status
    else:
        awaiting_step = None
    ordered_rows = [rows[task_id] for task_id in graph.topological_order()]
    states = [row["state"] for row in ordered_rows]
    status = (
        awaiting_status if awaiting_step is not None
        else "failed" if any(state in {TaskState.FAILED.value, TaskState.TIMED_OUT.value}
                             for state in states)
        else "cancelled" if TaskState.CANCELLED.value in states
        else "succeeded"
    )
    summary = {state.value: states.count(state.value) for state in TaskState}
    summary["awaiting_approval"] = states.count("awaiting_approval")
    summary["awaiting_input"] = states.count("awaiting_input")
    return {
        "schema_version": 1,
        "graph_id": graph.graph_id,
        "outcomes": ordered_rows,
        "events": events,
        "status": status,
        "summary": summary,
        "duration_ms_by_task": {
            task_id: elapsed_ns / 1_000_000
            for task_id, elapsed_ns in duration_ns.items() if task_id in selected
        },
        "condition_results": [
            condition_results[task_id] for task_id in graph.topological_order()
            if task_id in condition_results
        ],
        "selected_branch_task_ids": [
            task_id for task_id in graph.topological_order()
            if task_id in set(selected_branches)
        ],
    }


def _execute_workflow(
    graph: TaskGraph,
    concurrency: int,
    *,
    cached: dict[str, Any] | None = None,
    cached_states: dict[str, str] | None = None,
    execute_steps: set[str] | None = None,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    run_id: str | None = None,
    output_directory: str | Path | None = None,
) -> tuple[dict[str, Any], str | None, list[str]]:
    """Run until the next approval or human-input task, or finish the graph."""
    prior = cached or {}
    requested = ({task.task_id for task in graph.tasks}
                 if execute_steps is None else set(execute_steps))
    remaining = requested - prior.keys() if execute_steps is None else requested
    tasks = {task.task_id: task for task in graph.tasks}
    gate_step = next(
        (task_id for task_id in graph.topological_order()
         if task_id in remaining
         and tasks[task_id].payload.get("type") in {"approval", "human_input"}),
        None,
    )
    selected = remaining
    has_conditions = any(
        task.payload.get("condition") for task in graph.tasks if task.task_id in remaining
    )
    if has_conditions:
        gate_step = None
    elif gate_step is not None:
        selected = (_ancestors(graph, gate_step) | {gate_step}) & remaining
    awaiting_status = (
        "awaiting_input"
        if gate_step is not None and tasks[gate_step].payload.get("type") == "human_input"
        else "awaiting_approval"
    )
    timeline_recorder = _ExecutionTimelineRecorder()
    outcomes = _run_graph(
        graph,
        concurrency,
        cached=prior,
        cached_states=cached_states,
        execute_steps=selected,
        awaiting_step=gate_step,
        awaiting_status=awaiting_status,
        on_step=on_step,
        timeline_recorder=timeline_recorder,
        run_id=run_id,
        output_directory=output_directory,
        pause_at_gate=has_conditions,
    )
    if outcomes["status"] not in {"awaiting_approval", "awaiting_input"}:
        gate_step = None
    if outcomes.get("condition_results"):
        executed = {
            row["task_id"] for row in outcomes["outcomes"]
            if row["state"] not in {"pending", "skipped", "cancelled"}
        }
        executed_steps = [task_id for task_id in graph.topological_order() if task_id in executed]
    else:
        executed_steps = [task_id for task_id in graph.topological_order() if task_id in selected]
    outcomes["execution_timeline"] = timeline_recorder.entries
    return outcomes, gate_step, executed_steps


def _ancestors(graph: TaskGraph, step_id: str) -> set[str]:
    tasks = {task.task_id: task for task in graph.tasks}
    needed = set()
    pending = list(tasks[step_id].depends_on)
    while pending:
        dependency = pending.pop()
        if dependency in needed:
            continue
        needed.add(dependency)
        pending.extend(tasks[dependency].depends_on)
    return needed


def _dependency_text(dependencies: dict[str, Any]) -> str:
    return " ".join(_display_value(value) for value in dependencies.values())


def _display_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _runs_dir(path: str | Path) -> Path:
    directory = Path(path)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _write_record(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _read_run_record(path: Path, run_id: str) -> dict[str, Any]:
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("run id must be a 32-character lowercase hexadecimal id")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError(f"saved run {run_id} was not found") from error
    if (not isinstance(record, dict) or record.get("schema_version") != SCHEMA_VERSION
            or record.get("run_id") != run_id):
        raise ValueError(f"saved run {run_id} has an invalid run record")
    return record


def _read_record(runs: str | Path, run_id: str) -> dict[str, Any]:
    return _read_run_record(_run_record_path(_runs_dir(runs), run_id), run_id)


def _run_record_path(runs: str | Path, run_id: str) -> Path:
    return Path(runs) / f"{run_id}.json"


def _resume_selection(
    graph: TaskGraph, step_records: dict[str, Any]
) -> tuple[set[str], set[str]]:
    order = graph.topological_order()
    retry_steps = {
        task_id
        for task_id in order
        if step_records.get(task_id, {}).get("status")
        in {"failed", "timed_out", "cancelled"}
    }
    if not retry_steps:
        raise ValueError("run has no failed, timed out, or cancelled steps to resume")

    selected = set(retry_steps)
    tasks = {task.task_id: task for task in graph.tasks}
    for task_id in order:
        if set(tasks[task_id].depends_on) & selected:
            selected.add(task_id)
    return retry_steps, selected


def _publish_json(
    store: FileArtifactStore,
    value: Any,
    *,
    run_id: str,
    task_id: str,
    kind: str,
    parents: tuple[str, ...] = (),
    provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    reference = store.publish(
        [canonical_json(value)],
        media_type="application/json",
        producer_run=run_id,
        run_scope=run_id,
        task_id=task_id,
        parent_digests=parents,
        provenance={"kind": kind, **(provenance or {})},
    )
    return reference.to_dict()


def _read_json_artifact(
    store: FileArtifactStore, reference_data: dict[str, Any], allowed_scopes: list[str]
) -> Any:
    reference = ArtifactRef.from_dict(reference_data)
    if reference.run_scope not in allowed_scopes:
        raise ValueError("run artifact refers to an unlisted artifact scope")
    raw = b"".join(store.open(reference, authorized_runs=[reference.run_scope]))
    try:
        return json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("run artifact is not valid JSON") from error


def _save_step_artifacts(
    store: FileArtifactStore,
    graph: TaskGraph,
    run_id: str,
    outcomes: dict[str, Any],
    *,
    source_run_id: str | None,
    boundary_step: str | None,
    reused_steps: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    task_by_id = {task.task_id: task for task in graph.tasks}
    outcome_by_id = {row["task_id"]: row for row in outcomes["outcomes"]}
    prior_steps = reused_steps or {}
    saved: dict[str, dict[str, Any]] = {}
    unmatched_conditions = {
        row["step_id"] for row in outcomes.get("condition_results", [])
        if not row["matched"]
    }
    conditional_run = bool(outcomes.get("condition_results"))
    for step_id in graph.topological_order():
        outcome = outcome_by_id[step_id]
        if step_id in unmatched_conditions:
            continue
        if conditional_run and outcome["state"] in {"pending", "skipped"}:
            continue
        if step_id in prior_steps:
            saved[step_id] = prior_steps[step_id]
            continue
        task = task_by_id[step_id]
        if outcome["state"] in {"pending", "cancelled", "skipped"}:
            saved[step_id] = {
                "status": outcome["state"],
                "duration_ms": outcomes.get("duration_ms_by_task", {}).get(step_id),
                "input_ref": None,
                "output_ref": None,
            }
            continue
        dependency_values = {
            dependency: outcome_by_id[dependency].get("result")
            for dependency in task.depends_on
            if outcome_by_id[dependency]["state"] == "succeeded"
        }
        dependency_refs = [
            saved[dependency].get("output_ref")
            for dependency in task.depends_on
            if saved.get(dependency, {}).get("output_ref")
        ]
        input_value = {
            "payload": task.payload,
            "dependencies": dependency_values,
        }
        input_ref = _publish_json(
            store,
            input_value,
            run_id=run_id,
            task_id=f"{step_id}.input",
            kind="run-replay-input",
            parents=tuple(ArtifactRef.from_dict(ref).digest for ref in dependency_refs),
            provenance={"source_run_id": source_run_id, "boundary_step": boundary_step,
                        "step_id": step_id},
        )
        output_ref = None
        if outcome["state"] in {"succeeded", "awaiting_approval", "awaiting_input"}:
            output_digest = "sha256:" + hashlib.sha256(
                canonical_json(outcome.get("result"))
            ).hexdigest()
            safe_parents = tuple(
                parent for parent in (ArtifactRef.from_dict(input_ref).digest,)
                if output_digest not in store.lineage(parent)["paths"]
                and output_digest != parent
            )
            output_ref = _publish_json(
                store,
                outcome.get("result"),
                run_id=run_id,
                task_id=f"{step_id}.output",
                kind="run-replay-output",
                parents=safe_parents,
                provenance={"source_run_id": source_run_id, "boundary_step": boundary_step,
                            "step_id": step_id},
            )
        saved[step_id] = {
            "status": outcome["state"],
            "duration_ms": outcomes.get("duration_ms_by_task", {}).get(step_id),
            "input_ref": input_ref,
            "output_ref": output_ref,
        }
    return saved


def _record_outcomes(outcomes: dict[str, Any]) -> dict[str, Any]:
    return {
        **{
            key: value
            for key, value in outcomes.items()
            if key not in {"outcomes", "duration_ms_by_task", "execution_timeline"}
        },
        "outcomes": [
            {key: value for key, value in row.items() if key != "result"}
            for row in outcomes["outcomes"]
        ],
    }


def create_run(
    workflow_path: str | Path,
    *,
    runs: str | Path,
    artifacts: str | Path,
) -> dict[str, Any]:
    workflow, graph, concurrency = _read_workflow(workflow_path)
    run_id = uuid.uuid4().hex
    created_at = datetime.now(UTC).isoformat(timespec="seconds")
    started_ns = time.monotonic_ns()
    outcomes, approval_step, executed_steps = _execute_workflow(
        graph, concurrency, run_id=run_id
    )
    saved_steps = _save_step_artifacts(
        FileArtifactStore(artifacts), graph, run_id, outcomes,
        source_run_id=None, boundary_step=None,
    )
    record = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "created_at": created_at,
        "duration_ms": (time.monotonic_ns() - started_ns) / 1_000_000,
        "kind": "original",
        "source_run_id": None,
        "boundary_step": None,
        "status": outcomes["status"],
        "workflow": workflow,
        "execution_timeline": outcomes.get("execution_timeline", []),
        "outcomes": _record_outcomes(outcomes),
        "steps": saved_steps,
        "approvals": [],
        "reused_steps": [],
        "executed_steps": executed_steps,
        "artifact_scopes": [run_id],
    }
    _write_record(_runs_dir(runs) / f"{run_id}.json", record)
    return _summary(record)


def _with_input_overrides(
    graph: TaskGraph, input_overrides: dict[str, Any] | None
) -> tuple[TaskGraph, dict[str, Any]]:
    overrides = {} if input_overrides is None else input_overrides
    if not isinstance(overrides, dict):
        raise ValueError("input overrides must be an object keyed by step id")
    if any(not isinstance(task_id, str) for task_id in overrides):
        raise ValueError("input override step ids must be text")
    task_ids = {task.task_id for task in graph.tasks}
    unknown = set(overrides) - task_ids
    if unknown:
        raise ValueError(f"input override references unknown step {sorted(unknown)[0]!r}")
    for value in overrides.values():
        canonical_json(value)
    tasks = tuple(
        TaskSpec(
            task.task_id,
            task.depends_on,
            task.required_capabilities,
            task.deadline_seconds,
            task.max_attempts,
            {**task.payload, "input": overrides[task.task_id]}
            if task.task_id in overrides else task.payload,
        )
        for task in graph.tasks
    )
    return TaskGraph(graph.graph_id, tasks, graph.schema_version, graph.max_tasks), overrides


def plan_saved_replay(
    run_id: str,
    *,
    input_overrides: dict[str, Any] | None = None,
    runs: str | Path,
) -> dict[str, Any]:
    """Show the saved workflow and edited inputs that a full replay will execute."""
    source = _read_record(runs, run_id)
    _, graph, concurrency = _read_workflow_document(source.get("workflow", {}))
    replay_graph, overrides = _with_input_overrides(graph, input_overrides)
    return {
        "source_run_id": run_id,
        "source_status": source.get("status"),
        "workflow": {
            **source["workflow"],
            "max_concurrency": concurrency,
            "tasks": [task.to_dict() for task in replay_graph.tasks],
        },
        "inputs": [
            {
                "step_id": task.task_id,
                "value": task.payload.get("input"),
                "source": "override" if task.task_id in overrides else (
                    "configured" if "input" in task.payload else "dependencies"
                ),
            }
            for task in replay_graph.tasks
        ],
        "input_overrides": overrides,
        "execute_steps": list(replay_graph.topological_order()),
        "reused_steps": [],
    }


def replay_saved_run(
    run_id: str,
    *,
    input_overrides: dict[str, Any] | None = None,
    runs: str | Path,
    artifacts: str | Path,
) -> dict[str, Any]:
    """Execute a saved workflow as a new run with optional step input overrides."""
    source = _read_record(runs, run_id)
    _, graph, concurrency = _read_workflow_document(source.get("workflow", {}))
    replay_graph, overrides = _with_input_overrides(graph, input_overrides)
    replay_id = uuid.uuid4().hex
    created_at = datetime.now(UTC).isoformat(timespec="seconds")
    started_ns = time.monotonic_ns()
    outcomes, approval_step, executed_steps = _execute_workflow(
        replay_graph, concurrency, run_id=replay_id
    )
    replay_steps = _save_step_artifacts(
        FileArtifactStore(artifacts),
        replay_graph,
        replay_id,
        outcomes,
        source_run_id=run_id,
        boundary_step=None,
    )
    record = {
        "schema_version": SCHEMA_VERSION,
        "run_id": replay_id,
        "created_at": created_at,
        "duration_ms": (time.monotonic_ns() - started_ns) / 1_000_000,
        "kind": "replay",
        "replay_mode": "full",
        "source_run_id": run_id,
        "boundary_step": None,
        "input_overrides": overrides,
        "status": outcomes["status"],
        "workflow": {
            **source["workflow"],
            "tasks": [task.to_dict() for task in replay_graph.tasks],
        },
        "execution_timeline": outcomes.get("execution_timeline", []),
        "outcomes": _record_outcomes(outcomes),
        "steps": replay_steps,
        "approvals": [],
        "reused_steps": [],
        "executed_steps": executed_steps,
        "artifact_scopes": [replay_id],
    }
    _write_record(_runs_dir(runs) / f"{replay_id}.json", record)
    return {
        **_summary(record),
        "original_run_id": run_id,
        "replay_run_id": replay_id,
        "input_overrides": overrides,
    }


def list_steps(
    run_id: str,
    *,
    runs: str | Path,
) -> dict[str, Any]:
    record = _read_record(runs, run_id)
    graph = _graph_from_record(record)
    step_records = record.get("steps", {})
    return {
        "run_id": run_id,
        "kind": record.get("kind"),
        "status": record.get("status"),
        "steps": [
            {
                "step_id": task_id,
                "status": step_records.get(task_id, {}).get("status", "missing"),
                "replayable": (record.get("status") == "succeeded"
                               and bool(step_records.get(task_id, {}).get("output_ref"))),
            }
            for task_id in graph.topological_order() if task_id in step_records
        ],
    }


def run_timeline(
    run_id: str,
    *,
    runs: str | Path,
) -> dict[str, Any]:
    """Return saved execution attempts and placeholders for steps without attempts."""
    record = _read_record(runs, run_id)
    graph = _graph_from_record(record)
    timeline = record.get("execution_timeline", [])
    entries = [entry for entry in timeline if isinstance(entry, dict)] if isinstance(
        timeline, list
    ) else []
    steps = [dict(entry) for entry in entries]
    recorded_step_ids = {
        entry.get("step_id") for entry in entries
        if isinstance(entry.get("step_id"), str)
    }

    saved_steps = record.get("steps", {})
    outcome_rows = record.get("outcomes", {}).get("outcomes", [])
    outcome_by_id = {
        row["task_id"]: row
        for row in outcome_rows
        if isinstance(row, dict) and isinstance(row.get("task_id"), str)
    }
    absent_step_ids = []
    for task_id in graph.topological_order():
        if task_id in recorded_step_ids:
            continue
        absent_step_ids.append(task_id)
        saved_step = saved_steps.get(task_id, {}) if isinstance(saved_steps, dict) else {}
        status = saved_step.get("status") if isinstance(saved_step, dict) else None
        if not isinstance(status, str):
            outcome = outcome_by_id.get(task_id, {})
            status = outcome.get("state") if isinstance(outcome, dict) else None
        steps.append({
            "step_id": task_id,
            "status": status if isinstance(status, str) else "missing",
            "start_order": None,
            "step_started_at": None,
            "duration_ms": None,
        })

    result = {
        "run_id": run_id,
        "status": record.get("status", "unknown"),
        "steps": steps,
    }
    existing_missing = record.get("missing_steps")
    if isinstance(existing_missing, list):
        absent_step_ids = [
            *[item for item in existing_missing if isinstance(item, str)],
            *[item for item in absent_step_ids if item not in existing_missing],
        ]
    if absent_step_ids:
        result["missing_steps"] = absent_step_ids
    for key in (
        "record_complete",
        "timeline_complete",
        "is_complete",
        "record_completeness",
        "record_integrity",
        "integrity",
    ):
        if key in record:
            result[key] = record[key]
    return result


def _graph_from_record(record: dict[str, Any]) -> TaskGraph:
    workflow = record.get("workflow")
    if not isinstance(workflow, dict):
        raise ValueError("saved run has no workflow definition")
    _, graph, _ = _read_workflow_document(workflow)
    return graph


def _read_workflow_document(document: dict[str, Any]) -> tuple[dict[str, Any], TaskGraph, int]:
    graph = TaskGraph.from_dict({
        "schema_version": document.get("schema_version"),
        "id": document.get("id"),
        "tasks": document.get("tasks"),
    })
    if not graph.tasks:
        raise ValueError("saved workflow has no tasks")
    concurrency = document.get("max_concurrency", 1)
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
        raise ValueError("saved workflow has an invalid max_concurrency")
    _validate_operations(graph.tasks)
    return document, graph, concurrency


def _is_openable_file(path: str) -> bool:
    try:
        target = Path(path)
        if not target.is_file():
            return False
        with target.open("rb"):
            return True
    except (OSError, ValueError):
        return False


def show_run(
    run_id: str,
    *,
    runs: str | Path,
    artifacts: str | Path,
) -> dict[str, Any]:
    record = _read_record(runs, run_id)
    graph = _graph_from_record(record)
    artifact_store = FileArtifactStore(artifacts)
    allowed_scopes = record.get("artifact_scopes", [])
    outcome_by_id = {
        outcome["task_id"]: outcome
        for outcome in record.get("outcomes", {}).get("outcomes", [])
    }
    details = []
    saved_step_records = record.get("steps", {})
    for task_id in graph.topological_order():
        if task_id not in saved_step_records:
            continue
        step = saved_step_records.get(task_id, {})
        input_document = (
            _read_json_artifact(artifact_store, step["input_ref"], allowed_scopes)
            if step.get("input_ref") else None
        )
        output = (
            _read_json_artifact(artifact_store, step["output_ref"], allowed_scopes)
            if step.get("output_ref") else None
        )
        details.append({
            "step_id": task_id,
            "status": step.get("status", "missing"),
            "input": input_document,
            "output": output,
            "error": (
                redact_credentials(error)
                if isinstance(error := outcome_by_id.get(task_id, {}).get("error"), str)
                else error
            ),
            "duration_ms": step.get("duration_ms"),
            "input_artifact": step.get("input_ref"),
            "output_artifact": step.get("output_ref"),
        })
    approval = _current_approval(record, graph, details)
    failures = []
    error_messages = []
    for step in details:
        status = step["status"]
        if status not in {"failed", "timed_out"}:
            continue
        localized_status = "超时" if status == "timed_out" else "失败"
        error = step.get("error")
        error_text = (
            error.strip()
            if isinstance(error, str) and error.strip()
            else "历史运行记录未保存错误信息"
        )
        failures.append({
            "步骤ID": step["step_id"],
            "状态": localized_status,
            "错误": error_text,
        })
        error_messages.append(f"步骤 {step['step_id']} {localized_status}：{error_text}")

    task_by_id = {task.task_id: task for task in graph.tasks}
    generated_artifacts = []
    for step in details:
        output = step.get("output")
        if (
            step["status"] != "succeeded"
            or task_by_id[step["step_id"]].payload.get("operation") != "write_file"
            or not isinstance(output, dict)
            or not isinstance(output.get("path"), str)
            or not output["path"]
            or not _is_openable_file(output["path"])
        ):
            continue
        path = Path(output["path"])
        try:
            size = path.stat().st_size
        except OSError:
            continue
        generated_artifacts.append({
            "步骤ID": step["step_id"],
            "名称": output.get("filename") or path.name,
            "大小（字节）": size,
            "位置": str(path),
        })
    artifact_paths = [artifact["位置"] for artifact in generated_artifacts]
    return {
        **_summary(record),
        "失败步骤": failures,
        "错误摘要": "\n".join(error_messages) if error_messages else "没有失败或超时步骤",
        "已生成成果路径": artifact_paths,
        "已生成成果": generated_artifacts,
        "workflow": record.get("workflow", {}),
        "linked_runs": _linked_runs(runs, record),
        "replay_action": {
            "review": shlex.join([
                "omniagent", "run-replay", "plan", run_id,
                "--runs", str(runs), "--artifacts", str(artifacts),
            ]),
            "launch": shlex.join([
                "omniagent", "run-replay", "rerun", run_id,
                "--runs", str(runs), "--artifacts", str(artifacts),
            ]),
        },
        "approval": approval,
        "human_input": _current_human_input(record, graph, details),
        "approvals": record.get("approvals", []),
        "human_inputs": record.get("human_inputs", []),
        "condition_results": record.get("outcomes", {}).get("condition_results", []),
        "selected_branch_task_ids": record.get("outcomes", {}).get(
            "selected_branch_task_ids", []
        ),
        "steps": details,
    }


def export_run_artifacts(
    run_id: str,
    *,
    runs: str | Path,
    artifacts: str | Path,
    output_directory: str | Path,
) -> dict[str, Any]:
    """Export successful file outputs and a Chinese inventory from a saved run."""
    run = show_run(run_id, runs=runs, artifacts=artifacts)
    tasks = {
        task.get("id"): task
        for task in run.get("workflow", {}).get("tasks", [])
        if isinstance(task, dict) and isinstance(task.get("id"), str)
    }
    root = Path(output_directory).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    exported: list[dict[str, Any]] = []
    skipped_conflicts: list[dict[str, str]] = []
    missing_artifacts: list[dict[str, str]] = []
    written_files: list[str] = []
    used_names = {"运行产物说明.md"}
    for step in run.get("steps", []):
        task = tasks.get(step.get("step_id"), {})
        output = step.get("output")
        payload = task.get("payload", {})
        if (
            step.get("status") != "succeeded"
            or not isinstance(payload, dict)
            or payload.get("operation") != "write_file"
            or not isinstance(output, dict)
            or not isinstance(output.get("path"), str)
            or not output["path"]
        ):
            continue
        task_id = step["step_id"]
        filename = _validate_output_filename(task_id, output.get("filename"))
        source = Path(output["path"]).expanduser()
        if not _is_openable_file(str(source)):
            missing_artifacts.append({
                "task_id": task_id,
                "filename": filename,
                "path": str(source),
            })
            continue
        exported_name = filename
        duplicate_index = 2
        while exported_name in used_names:
            name = Path(filename)
            exported_name = f"{name.stem} ({duplicate_index}){name.suffix}"
            duplicate_index += 1
        used_names.add(exported_name)
        destination = root / exported_name
        try:
            with source.open("rb") as source_file:
                with destination.open("xb") as destination_file:
                    shutil.copyfileobj(source_file, destination_file)
        except FileExistsError:
            skipped_conflicts.append({
                "task_id": task_id,
                "filename": exported_name,
                "path": str(destination),
            })
            continue
        except OSError:
            raise ValueError(f"无法写入导出目标：{destination}") from None
        written_files.append(exported_name)
        exported.append({
            "task_id": task_id,
            "filename": exported_name,
            "path": str(destination),
            "size_bytes": destination.stat().st_size,
        })

    workflow = run.get("workflow", {})
    run_status = run.get("status", "unknown")
    status_label = {
        "succeeded": "成功",
        "failed": "失败",
        "timed_out": "超时",
        "cancelled": "已取消",
    }.get(run_status, run_status)
    lines = [
        "# 任务运行产物说明",
        "",
        f"- 运行 ID：{run_id}",
        f"- 任务：{workflow.get('name') or workflow.get('id') or '未命名工作流'}",
        f"- 运行状态：{status_label}",
        f"- 可导出产物数量：{len(exported)}",
        "",
        "## 文件清单",
    ]
    if exported:
        lines.extend(
            f"- `{item['filename']}`（步骤 `{item['task_id']}`），"
            f"{item['size_bytes']} 字节，位置：`{item['path']}`"
            for item in exported
        )
    else:
        lines.append("- 本次运行没有可导出的文件产物。")
    if skipped_conflicts:
        lines.extend(("", "## 同名文件未覆盖"))
        lines.extend(
            f"- `{item['filename']}` 已存在，保留原文件：`{item['path']}`"
            for item in skipped_conflicts
        )
    if missing_artifacts:
        lines.extend(("", "## 源产物不可用"))
        lines.extend(
            f"- `{item['filename']}`（步骤 `{item['task_id']}`）不存在或无法读取：`{item['path']}`"
            for item in missing_artifacts
        )
    lines.append("")
    description_name = "运行产物说明.md"
    duplicate_index = 2
    while True:
        description_path = root / description_name
        try:
            with description_path.open("x", encoding="utf-8") as description_file:
                description_file.write("\n".join(lines))
        except FileExistsError:
            skipped_conflicts.append({
                "task_id": "说明文件",
                "filename": description_path.name,
                "path": str(description_path),
            })
            description_name = f"运行产物说明 ({duplicate_index}).md"
            duplicate_index += 1
            continue
        except OSError as error:
            raise ValueError(f"无法写入产物说明文件：{description_path}") from error
        written_files.append(description_path.name)
        break

    return {
        "run_id": run_id,
        "output_directory": str(root),
        "artifact_count": len(exported),
        "artifacts": exported,
        "skipped_conflicts": skipped_conflicts,
        "missing_artifacts": missing_artifacts,
        "files": written_files,
    }


def render_run_summary(run: dict[str, Any]) -> str:
    """Render a compact, shareable summary from an artifact-resolved run."""
    status = run.get("status", "unknown")
    status_label = {
        "succeeded": "成功",
        "failed": "失败",
        "timed_out": "超时",
        "cancelled": "已取消",
        "rejected": "已拒绝",
        "awaiting_approval": "等待审批",
        "awaiting_input": "等待人工输入",
        "running": "运行中",
        "pending": "待执行",
    }.get(status, "未知")
    duration_ms = run.get("duration_ms")
    duration = "未记录" if duration_ms is None else f"{duration_ms / 1000:.3f} 秒"
    workflow = run.get("workflow", {})
    lines = [
        "运行摘要",
        f"任务：{_summary_text(workflow.get('name') or workflow.get('id') or '未命名任务')}",
        f"运行 ID：{run['run_id']}",
        f"状态：{status_label}（{status}）",
        f"耗时：{duration}",
        "关键输出：",
    ]
    successful_steps = [step for step in run.get("steps", []) if step["status"] == "succeeded"]
    successful_ids = {step["step_id"] for step in successful_steps}
    consumed = {
        dependency
        for task in workflow.get("tasks", []) if task["id"] in successful_ids
        for dependency in task.get("depends_on", [])
    }
    outputs = [step for step in successful_steps if step["step_id"] not in consumed]
    for step in outputs[-3:]:
        lines.append(f"- {_summary_text(step['step_id'])}：{_summary_text(step.get('output'))}")
    if not outputs:
        lines.append("- 暂无已完成输出")
    if len(outputs) > 3:
        lines.append(f"- 另有 {len(outputs) - 3} 项输出，可用 show 查看完整记录")
    failures = [step for step in run.get("steps", []) if step["status"] in {"failed", "timed_out"}]
    if failures:
        lines.append("失败步骤：")
        for step in failures[:3]:
            error = step.get("error") or "历史运行记录未保存错误信息"
            lines.append(f"- {_summary_text(step['step_id'])}：{_summary_text(error)}")
        if len(failures) > 3:
            lines.append(f"- 另有 {len(failures) - 3} 个失败步骤，可用 show 查看完整记录")
    return "\n".join(lines)


def _summary_text(value: Any) -> str:
    text = " ".join(redact_credentials(_display_value(value)).split())
    return text if len(text) <= 240 else text[:239] + "…"


def _current_approval(
    record: dict[str, Any], graph: TaskGraph, details: list[dict[str, Any]]
) -> dict[str, Any] | None:
    detail_by_id = {item["step_id"]: item for item in details}
    approvals = record.get("approvals", [])
    tasks = {task.task_id: task for task in graph.tasks}

    selected = next(
        (step_id for step_id in graph.topological_order()
         if detail_by_id.get(step_id, {}).get("status") == "awaiting_approval"),
        None,
    )
    if selected is None:
        selected = next(
            (step_id for step_id in graph.topological_order()
             if detail_by_id.get(step_id, {}).get("status") == "rejected"),
            None,
        )
    if selected is None:
        selected = next(
            (item.get("step_id") for item in reversed(approvals)
             if item.get("decision") in {"approve", "reject"}
             and item.get("step_id") in tasks),
            None,
        )
    if selected is None:
        return None

    state = detail_by_id[selected]["status"]
    status = ("pending" if state == "awaiting_approval"
              else "rejected" if state == "rejected" else "approved")
    return {
        "step_id": selected,
        "prompt": tasks[selected].payload.get("prompt", ""),
        "result": detail_by_id[selected]["output"],
        "status": status,
        "comments": [item for item in approvals if item.get("step_id") == selected],
    }


def _current_human_input(
    record: dict[str, Any], graph: TaskGraph, details: list[dict[str, Any]]
) -> dict[str, Any] | None:
    detail_by_id = {item["step_id"]: item for item in details}
    tasks = {task.task_id: task for task in graph.tasks}
    selected = next(
        (step_id for step_id in graph.topological_order()
         if detail_by_id.get(step_id, {}).get("status") == "awaiting_input"),
        None,
    )
    if selected is not None:
        default_text = detail_by_id[selected].get("output")
        if not isinstance(default_text, str):
            default_text = _display_value(default_text) if default_text is not None else ""
        return {
            "step_id": selected,
            "prompt": tasks[selected].payload.get("prompt", ""),
            "status": "pending",
            "default_text": default_text,
            "default_value": default_text,
        }

    human_inputs = record.get("human_inputs", [])
    if not isinstance(human_inputs, list):
        return None
    submitted = next(
        (item for item in reversed(human_inputs)
         if isinstance(item, dict) and item.get("step_id") in tasks
         and tasks[item["step_id"]].payload.get("type") == "human_input"),
        None,
    )
    if submitted is None:
        return None
    value = submitted.get("text", "")
    return {
        "step_id": submitted["step_id"],
        "prompt": tasks[submitted["step_id"]].payload.get("prompt", ""),
        "status": "submitted",
        "value": value,
        "text": value,
    }


def resume_run(
    run_id: str,
    *,
    runs: str | Path,
    artifacts: str | Path,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    output_directory: str | Path | None = None,
) -> dict[str, Any]:
    """Retry unsuccessful workflow steps and their descendants in the existing run."""
    with _RUN_LOCKS_GUARD:
        lock = _RUN_LOCKS.setdefault(run_id, threading.RLock())
    with lock:
        record = _read_record(runs, run_id)
        _, graph, concurrency = _read_workflow_document(record["workflow"])
        step_records = record.get("steps", {})
        _, selected = _resume_selection(graph, step_records)

        artifact_store = FileArtifactStore(artifacts)
        allowed_scopes = record.get("artifact_scopes", [])
        cached: dict[str, Any] = {}
        cached_states: dict[str, str] = {}
        reused_steps: dict[str, dict[str, Any]] = {}
        for task in graph.tasks:
            task_id = task.task_id
            if task_id in selected:
                continue
            step = step_records.get(task_id, {})
            reused_steps[task_id] = dict(step)
            state = step.get("status")
            if state is not None:
                cached_states[task_id] = state
            if state == "succeeded":
                if not step.get("output_ref"):
                    raise ValueError(f"completed step {task_id!r} has no saved output")
                cached[task_id] = _read_json_artifact(
                    artifact_store, step["output_ref"], allowed_scopes
                )

        started_ns = time.monotonic_ns()
        outcomes, _, executed = _execute_workflow(
            graph,
            concurrency,
            cached=cached,
            cached_states=cached_states,
            execute_steps=selected,
            on_step=on_step,
            run_id=run_id,
            output_directory=output_directory,
        )
        previous_outcomes = record.get("outcomes", {})
        previous_rows = {
            row["task_id"]: row
            for row in previous_outcomes.get("outcomes", [])
            if isinstance(row, dict) and isinstance(row.get("task_id"), str)
        }
        for row in outcomes["outcomes"]:
            task_id = row["task_id"]
            previous = previous_rows.get(task_id)
            if task_id not in selected and previous is not None:
                result = row.get("result")
                row.update(previous)
                if result is not None:
                    row["result"] = result
            elif task_id in selected and previous is not None:
                row["attempts"] = previous.get("attempts", 0) + row.get("attempts", 0)

        outcomes["events"] = [
            *previous_outcomes.get("events", []), *outcomes.get("events", [])
        ]
        new_condition_results = outcomes.get("condition_results", [])
        condition_results_by_id = {
            row["step_id"]: row
            for row in previous_outcomes.get("condition_results", [])
            if isinstance(row, dict) and isinstance(row.get("step_id"), str)
        }
        condition_results_by_id.update({
            row["step_id"]: row
            for row in new_condition_results
            if isinstance(row, dict) and isinstance(row.get("step_id"), str)
        })
        outcomes["condition_results"] = [
            condition_results_by_id[task_id]
            for task_id in graph.topological_order()
            if task_id in condition_results_by_id
        ]
        outcomes["selected_branch_task_ids"] = [
            row["step_id"]
            for row in outcomes["condition_results"]
            if row.get("matched")
        ]

        record["steps"] = _save_step_artifacts(
            artifact_store,
            graph,
            run_id,
            outcomes,
            source_run_id=record.get("source_run_id"),
            boundary_step=record.get("boundary_step"),
            reused_steps=reused_steps,
        )
        if record.get("duration_ms") is not None:
            record["duration_ms"] += (time.monotonic_ns() - started_ns) / 1_000_000
        states = [row["state"] for row in outcomes["outcomes"]]
        outcomes["summary"] = {state.value: states.count(state.value) for state in TaskState}
        outcomes["summary"]["awaiting_approval"] = states.count("awaiting_approval")
        outcomes["summary"]["awaiting_input"] = states.count("awaiting_input")
        if outcomes["status"] not in {"awaiting_approval", "awaiting_input"}:
            outcomes["status"] = (
                "failed" if any(state in {"failed", "timed_out"} for state in states)
                else "cancelled" if "cancelled" in states
                else "succeeded"
            )
        record["status"] = outcomes["status"]
        record["execution_timeline"] = _append_execution_timeline(
            record.get("execution_timeline"), outcomes.get("execution_timeline")
        )
        record["outcomes"] = _record_outcomes(outcomes)
        completed = set(record.get("executed_steps", [])) | set(executed)
        record["executed_steps"] = [
            task_id for task_id in graph.topological_order() if task_id in completed
        ]
        _write_record(_runs_dir(runs) / f"{run_id}.json", record)
        return show_run(run_id, runs=runs, artifacts=artifacts)


def retry_failed_run(
    run_id: str,
    *,
    runs: str | Path,
    artifacts: str | Path,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    output_directory: str | Path | None = None,
) -> dict[str, Any]:
    """Create a linked run that retries unsuccessful steps and their descendants."""
    with _RUN_LOCKS_GUARD:
        lock = _RUN_LOCKS.setdefault(run_id, threading.RLock())
    with lock:
        source = _read_record(runs, run_id)
        _, graph, concurrency = _read_workflow_document(source["workflow"])
        source_steps = source.get("steps", {})
        _, selected = _resume_selection(graph, source_steps)

        artifact_store = FileArtifactStore(artifacts)
        allowed_scopes = source.get("artifact_scopes", [])
        cached: dict[str, Any] = {}
        cached_states: dict[str, str] = {}
        preserved_steps: dict[str, dict[str, Any]] = {}
        for task in graph.tasks:
            task_id = task.task_id
            if task_id in selected:
                continue
            step = source_steps.get(task_id, {})
            preserved_steps[task_id] = dict(step)
            state = step.get("status")
            if state is not None:
                cached_states[task_id] = state
            if state == "succeeded":
                if not step.get("output_ref"):
                    raise ValueError(f"completed step {task_id!r} has no saved output")
                cached[task_id] = _read_json_artifact(
                    artifact_store, step["output_ref"], allowed_scopes
                )

        retry_id = uuid.uuid4().hex
        created_at = datetime.now(UTC).isoformat(timespec="seconds")
        started_ns = time.monotonic_ns()
        outcomes, _, executed = _execute_workflow(
            graph,
            concurrency,
            cached=cached,
            cached_states=cached_states,
            execute_steps=selected,
            on_step=on_step,
            run_id=retry_id,
            output_directory=output_directory,
        )

        previous_outcomes = source.get("outcomes", {})
        previous_rows = {
            row["task_id"]: row
            for row in previous_outcomes.get("outcomes", [])
            if isinstance(row, dict) and isinstance(row.get("task_id"), str)
        }
        for row in outcomes["outcomes"]:
            task_id = row["task_id"]
            previous = previous_rows.get(task_id)
            if task_id not in selected and previous is not None:
                result = row.get("result")
                row.update(previous)
                if result is not None:
                    row["result"] = result

        outcomes["events"] = outcomes.get("events", [])
        condition_results_by_id = {
            row["step_id"]: row
            for row in previous_outcomes.get("condition_results", [])
            if isinstance(row, dict) and isinstance(row.get("step_id"), str)
        }
        condition_results_by_id.update({
            row["step_id"]: row
            for row in outcomes.get("condition_results", [])
            if isinstance(row, dict) and isinstance(row.get("step_id"), str)
        })
        outcomes["condition_results"] = [
            condition_results_by_id[task_id]
            for task_id in graph.topological_order()
            if task_id in condition_results_by_id
        ]
        outcomes["selected_branch_task_ids"] = [
            row["step_id"]
            for row in outcomes["condition_results"]
            if row.get("matched")
        ]

        retry_steps = _save_step_artifacts(
            artifact_store,
            graph,
            retry_id,
            outcomes,
            source_run_id=run_id,
            boundary_step=None,
            reused_steps=preserved_steps,
        )
        record = {
            "schema_version": SCHEMA_VERSION,
            "run_id": retry_id,
            "created_at": created_at,
            "duration_ms": (time.monotonic_ns() - started_ns) / 1_000_000,
            "kind": "retry",
            "source_run_id": run_id,
            "boundary_step": None,
            "status": outcomes["status"],
            "workflow": source["workflow"],
            "execution_timeline": outcomes.get("execution_timeline", []),
            "outcomes": _record_outcomes(outcomes),
            "steps": retry_steps,
            "approvals": [],
            "reused_steps": [
                task_id for task_id in graph.topological_order()
                if task_id not in selected
                and source_steps.get(task_id, {}).get("status") == "succeeded"
            ],
            "executed_steps": [
                task_id for task_id in graph.topological_order() if task_id in selected
            ],
            "artifact_scopes": sorted(set(allowed_scopes) | {retry_id}),
        }
        _write_record(_runs_dir(runs) / f"{retry_id}.json", record)
        return {
            **_summary(record),
            "original_run_id": run_id,
            "retry_run_id": retry_id,
        }


def preview_resume_run(
    run_id: str,
    *,
    runs: str | Path,
) -> dict[str, Any]:
    """Preview which saved workflow steps a resume would execute and reuse."""
    record = _read_run_record(_run_record_path(runs, run_id), run_id)
    _, graph, _ = _read_workflow_document(record["workflow"])
    step_records = record.get("steps", {})
    retry_steps, selected = _resume_selection(graph, step_records)
    order = graph.topological_order()
    outcome_by_id = {
        row["task_id"]: row
        for row in record.get("outcomes", {}).get("outcomes", [])
        if isinstance(row, dict) and isinstance(row.get("task_id"), str)
    }
    failed_steps = []
    for task_id in order:
        if task_id not in retry_steps:
            continue
        error = outcome_by_id.get(task_id, {}).get("error")
        reason = (
            redact_credentials(error)
            if isinstance(error, str) and error.strip()
            else "历史运行记录未保存错误信息"
        )
        failed_steps.append({"step_id": task_id, "reason": reason})

    execute_steps = [task_id for task_id in order if task_id in selected]
    reuse_steps = [
        task_id
        for task_id in order
        if task_id not in selected
        and step_records.get(task_id, {}).get("status") == "succeeded"
    ]
    skipped_steps = [
        task_id
        for task_id in order
        if step_records.get(task_id, {}).get("status") == "skipped"
    ]
    next_steps = [task_id for task_id in execute_steps if task_id not in retry_steps]
    pending_steps = list(execute_steps)
    source_status = record.get("status")
    workflow_id = record.get("workflow", {}).get("id", graph.graph_id)
    return {
        "run_id": run_id,
        "workflow_id": workflow_id,
        "status": source_status,
        "source_status": source_status,
        "failed_steps": failed_steps,
        "skipped_steps": skipped_steps,
        "pending_steps": pending_steps,
        "completed_steps": list(reuse_steps),
        "next_steps": next_steps,
        "execute_steps": execute_steps,
        "reuse_steps": reuse_steps,
    }
def resume_human_input(
    run_id: str,
    text: str,
    *,
    runs: str | Path,
    artifacts: str | Path,
    output_directory: str | Path | None = None,
) -> dict[str, Any]:
    """Persist submitted text and continue a run from its pending human-input step."""
    if not isinstance(text, str):
        raise ValueError("human input must be text")
    with _RUN_LOCKS_GUARD:
        lock = _RUN_LOCKS.setdefault(run_id, threading.RLock())
    with lock:
        record = _read_record(runs, run_id)
        if record.get("status") != "awaiting_input":
            raise ValueError("run is not awaiting human input")
        graph = _graph_from_record(record)
        step_id = next(
            (task_id for task_id in graph.topological_order()
             if record.get("steps", {}).get(task_id, {}).get("status") == "awaiting_input"
             and next(task for task in graph.tasks if task.task_id == task_id)
             .payload.get("type") == "human_input"),
            None,
        )
        if step_id is None:
            raise ValueError("run has no pending human-input step")

        _, graph, concurrency = _read_workflow_document(record["workflow"])
        artifact_store = FileArtifactStore(artifacts)
        scopes = record.get("artifact_scopes", [])
        cached = {}
        reused_steps = {}
        for task in graph.tasks:
            step = record.get("steps", {}).get(task.task_id, {})
            if step.get("status") != "succeeded":
                continue
            if not step.get("output_ref"):
                raise ValueError(f"completed step {task.task_id!r} has no saved output")
            cached[task.task_id] = _read_json_artifact(
                artifact_store, step["output_ref"], scopes
            )
            reused_steps[task.task_id] = dict(step)
        cached[step_id] = text

        started_ns = time.monotonic_ns()
        outcomes, _, executed = _execute_workflow(
            graph,
            concurrency,
            cached=cached,
            run_id=run_id,
            output_directory=output_directory,
        )
        previous_outcomes = record.get("outcomes", {})
        previous_by_id = {
            row["task_id"]: row for row in previous_outcomes.get("outcomes", [])
        }
        for row in outcomes["outcomes"]:
            if row["task_id"] in cached and row["task_id"] in previous_by_id:
                row["attempts"] = previous_by_id[row["task_id"]].get("attempts", 0)
                row["error"] = previous_by_id[row["task_id"]].get("error")
        outcomes["events"] = [
            *previous_outcomes.get("events", []), *outcomes.get("events", [])
        ]
        previous_condition_results = previous_outcomes.get("condition_results", [])
        condition_results_by_id = {
            row["step_id"]: row
            for row in previous_condition_results
            if isinstance(row, dict) and isinstance(row.get("step_id"), str)
        }
        condition_results_by_id.update({
            row["step_id"]: row
            for row in outcomes.get("condition_results", [])
            if isinstance(row, dict) and isinstance(row.get("step_id"), str)
        })
        outcomes["condition_results"] = [
            condition_results_by_id[task_id]
            for task_id in graph.topological_order()
            if task_id in condition_results_by_id
        ]
        selected_branch_task_ids = set(previous_outcomes.get("selected_branch_task_ids", []))
        selected_branch_task_ids.update(outcomes.get("selected_branch_task_ids", []))
        outcomes["selected_branch_task_ids"] = [
            task_id for task_id in graph.topological_order()
            if task_id in selected_branch_task_ids
        ]
        record["steps"] = _save_step_artifacts(
            artifact_store,
            graph,
            run_id,
            outcomes,
            source_run_id=record.get("source_run_id"),
            boundary_step=record.get("boundary_step"),
            reused_steps=reused_steps,
        )
        if record.get("duration_ms") is not None:
            record["duration_ms"] += (time.monotonic_ns() - started_ns) / 1_000_000
        record.setdefault("human_inputs", []).append({
            "step_id": step_id,
            "text": text,
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        })
        record["status"] = outcomes["status"]
        record["execution_timeline"] = _append_execution_timeline(
            record.get("execution_timeline"), outcomes.get("execution_timeline")
        )
        record["outcomes"] = _record_outcomes(outcomes)
        completed = set(record.get("executed_steps", [])) | set(executed)
        record["executed_steps"] = [
            task_id for task_id in graph.topological_order() if task_id in completed
        ]
        _write_record(_runs_dir(runs) / f"{run_id}.json", record)
        return show_run(run_id, runs=runs, artifacts=artifacts)


def decide_approval(
    run_id: str,
    decision: str,
    comment: str = "",
    *,
    runs: str | Path,
    artifacts: str | Path,
) -> dict[str, Any]:
    """Record an approval comment or decision, resuming the graph when approved."""
    if decision not in {"comment", "approve", "reject"}:
        raise ValueError("decision must be comment, approve, or reject")
    if not isinstance(comment, str) or len(comment) > 4000:
        raise ValueError("approval comment must be text of at most 4000 characters")
    comment = comment.strip()
    if decision == "comment" and not comment:
        raise ValueError("approval comment must not be empty")

    with _RUN_LOCKS_GUARD:
        lock = _RUN_LOCKS.setdefault(run_id, threading.RLock())
    with lock:
        record = _read_record(runs, run_id)
        if record.get("status") != "awaiting_approval":
            raise ValueError("run is not awaiting approval")
        graph = _graph_from_record(record)
        step_id = next(
            (task_id for task_id in graph.topological_order()
             if record.get("steps", {}).get(task_id, {}).get("status") == "awaiting_approval"),
            None,
        )
        if step_id is None:
            raise ValueError("run has no pending approval step")

        approvals = record.setdefault("approvals", [])
        approvals.append({
            "step_id": step_id,
            "decision": decision,
            "comment": comment,
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        })
        if decision == "comment":
            _write_record(_runs_dir(runs) / f"{run_id}.json", record)
            return show_run(run_id, runs=runs, artifacts=artifacts)

        outcome_rows = record.get("outcomes", {}).get("outcomes", [])
        outcome_by_id = {row["task_id"]: row for row in outcome_rows}
        if decision == "reject":
            record["steps"][step_id]["status"] = "rejected"
            outcome_by_id[step_id]["state"] = "rejected"
            record["status"] = "rejected"
            record["outcomes"]["status"] = "rejected"
            summary = record["outcomes"].setdefault("summary", {})
            summary["awaiting_approval"] = 0
            summary["rejected"] = 1
            _write_record(_runs_dir(runs) / f"{run_id}.json", record)
            return show_run(run_id, runs=runs, artifacts=artifacts)

        _, graph, concurrency = _read_workflow_document(record["workflow"])
        artifact_store = FileArtifactStore(artifacts)
        scopes = record.get("artifact_scopes", [])
        cached = {}
        reused_steps = {}
        for task in graph.tasks:
            step = record.get("steps", {}).get(task.task_id, {})
            if step.get("status") not in {"succeeded", "awaiting_approval"}:
                continue
            if not step.get("output_ref"):
                raise ValueError(f"completed step {task.task_id!r} has no saved output")
            cached[task.task_id] = _read_json_artifact(
                artifact_store, step["output_ref"], scopes
            )
            reused_steps[task.task_id] = dict(step)
        reused_steps[step_id]["status"] = "succeeded"

        started_ns = time.monotonic_ns()
        outcomes, _, executed = _execute_workflow(
            graph, concurrency, cached=cached, run_id=run_id
        )
        previous_outcomes = record.get("outcomes", {})
        previous_by_id = {
            row["task_id"]: row for row in previous_outcomes.get("outcomes", [])
        }
        for row in outcomes["outcomes"]:
            if row["task_id"] in cached and row["task_id"] in previous_by_id:
                row["attempts"] = previous_by_id[row["task_id"]].get("attempts", 0)
                row["error"] = previous_by_id[row["task_id"]].get("error")
        outcomes["events"] = [
            *previous_outcomes.get("events", []), *outcomes.get("events", [])
        ]
        record["steps"] = _save_step_artifacts(
            artifact_store,
            graph,
            run_id,
            outcomes,
            source_run_id=record.get("source_run_id"),
            boundary_step=record.get("boundary_step"),
            reused_steps=reused_steps,
        )
        if record.get("duration_ms") is not None:
            record["duration_ms"] += (time.monotonic_ns() - started_ns) / 1_000_000
        record["status"] = outcomes["status"]
        record["execution_timeline"] = _append_execution_timeline(
            record.get("execution_timeline"), outcomes.get("execution_timeline")
        )
        record["outcomes"] = _record_outcomes(outcomes)
        completed = set(record.get("executed_steps", [])) | set(executed)
        record["executed_steps"] = [
            task_id for task_id in graph.topological_order() if task_id in completed
        ]
        _write_record(_runs_dir(runs) / f"{run_id}.json", record)
        return show_run(run_id, runs=runs, artifacts=artifacts)


def _linked_runs(runs: str | Path, record: dict[str, Any]) -> dict[str, Any]:
    run_id = record["run_id"]
    replays = []
    retries = []
    for path in _runs_dir(runs).glob("*.json"):
        if path.stem == run_id or not _RUN_ID.fullmatch(path.stem):
            continue
        try:
            candidate = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (isinstance(candidate, dict) and candidate.get("run_id") == path.stem
                and candidate.get("source_run_id") == run_id):
            if candidate.get("kind") == "retry":
                retries.append(candidate["run_id"])
            else:
                replays.append(candidate["run_id"])
    return {
        "source_run_id": record.get("source_run_id"),
        "replay_run_ids": sorted(replays),
        "retry_run_ids": sorted(retries),
    }


def replay_run(
    run_id: str,
    *,
    step_id: str,
    edited_input: Any,
    runs: str | Path,
    artifacts: str | Path,
) -> dict[str, Any]:
    (source, graph, artifact_store, previous_outputs, affected, source_steps,
     original_input) = _replay_plan_data(
        run_id, step_id=step_id, runs=runs, artifacts=artifacts
    )
    task_by_id = {task.task_id: task for task in graph.tasks}
    replay_tasks = tuple(
        TaskSpec(task.task_id, task.depends_on, task.required_capabilities,
                 task.deadline_seconds, task.max_attempts,
                 {**task.payload, "input": edited_input} if task.task_id == step_id
                 else task.payload)
        for task in graph.tasks
    )
    replay_graph = TaskGraph(graph.graph_id, replay_tasks, graph.schema_version, graph.max_tasks)
    replay_id = uuid.uuid4().hex
    created_at = datetime.now(UTC).isoformat(timespec="seconds")
    started_ns = time.monotonic_ns()
    outcomes, _, executed_steps = _execute_workflow(
        replay_graph,
        source["workflow"].get("max_concurrency", 1),
        cached=previous_outputs,
        execute_steps=affected,
        run_id=replay_id,
    )
    reused = {task_id: source_steps[task_id] for task_id in task_by_id if task_id not in affected}
    replay_steps = _save_step_artifacts(
        artifact_store,
        replay_graph,
        replay_id,
        outcomes,
        source_run_id=run_id,
        boundary_step=step_id,
        reused_steps=reused,
    )
    record = {
        "schema_version": SCHEMA_VERSION,
        "run_id": replay_id,
        "created_at": created_at,
        "duration_ms": (time.monotonic_ns() - started_ns) / 1_000_000,
        "kind": "replay",
        "source_run_id": run_id,
        "boundary_step": step_id,
        "edited_input": edited_input,
        "status": outcomes["status"],
        "workflow": {
            **source["workflow"],
            "tasks": [task.to_dict() for task in replay_graph.tasks],
        },
        "execution_timeline": outcomes.get("execution_timeline", []),
        "outcomes": _record_outcomes(outcomes),
        "steps": replay_steps,
        "approvals": [],
        "reused_steps": sorted(reused),
        "executed_steps": executed_steps,
        "artifact_scopes": sorted(set(source.get("artifact_scopes", [])) | {replay_id}),
    }
    _write_record(_runs_dir(runs) / f"{replay_id}.json", record)
    original_result = previous_outputs[step_id]
    replay_by_id = {item["task_id"]: item for item in outcomes["outcomes"]}
    comparison = []
    for affected_step in record["executed_steps"]:
        comparison.append({
            "step_id": affected_step,
            "role": "starting_step" if affected_step == step_id else "downstream",
            "original_output": previous_outputs[affected_step],
            "replay_output": replay_by_id[affected_step].get("result"),
            "original_artifact": source_steps[affected_step].get("output_ref"),
            "replay_artifact": replay_steps[affected_step].get("output_ref"),
            "status": replay_by_id[affected_step]["state"],
        })
    return {
        **_summary(record),
        "original_run_id": run_id,
        "replay_run_id": replay_id,
        "boundary": {
            "step_id": step_id,
            "original_input": original_input,
            "edited_input": edited_input,
            "original_output": original_result,
            "replay_output": replay_by_id[step_id].get("result"),
            "original_artifact": source_steps[step_id].get("output_ref"),
            "replay_artifact": replay_steps[step_id].get("output_ref"),
        },
        "comparison": comparison,
    }


def plan_replay(
    run_id: str,
    *,
    step_id: str,
    edited_input: Any,
    runs: str | Path,
    artifacts: str | Path,
) -> dict[str, Any]:
    source, graph, _, previous_outputs, affected, _, original_input = _replay_plan_data(
        run_id, step_id=step_id, runs=runs, artifacts=artifacts
    )
    return {
        "source_run_id": run_id,
        "source_status": source["status"],
        "boundary_step": step_id,
        "original_input": original_input,
        "edited_input": edited_input,
        "original_output": previous_outputs[step_id],
        "execute_steps": [
            task_id for task_id in graph.topological_order() if task_id in affected
        ],
        "reuse_steps": sorted(set(source["steps"]) - affected),
    }


def _replay_plan_data(
    run_id: str,
    *,
    step_id: str,
    runs: str | Path,
    artifacts: str | Path,
) -> tuple[
    dict[str, Any], TaskGraph, FileArtifactStore, dict[str, Any], set[str],
    dict[str, Any], Any,
]:
    source = _read_record(runs, run_id)
    if source.get("status") != "succeeded":
        raise ValueError("only a fully succeeded saved run can be replayed")
    graph = _graph_from_record(source)
    task_by_id = {task.task_id: task for task in graph.tasks}
    if step_id not in task_by_id:
        raise ValueError(f"step {step_id!r} is not in saved run {run_id}")
    source_steps = source.get("steps", {})
    if any(not source_steps.get(task.task_id, {}).get("output_ref") for task in graph.tasks):
        raise ValueError("saved run is missing a completed step artifact")
    allowed_scopes = source.get("artifact_scopes", [])
    artifact_store = FileArtifactStore(artifacts)
    previous_outputs = {
        task_id: _read_json_artifact(artifact_store, step["output_ref"], allowed_scopes)
        for task_id, step in source_steps.items()
    }
    original_input_document = _read_json_artifact(
        artifact_store, source_steps[step_id]["input_ref"], allowed_scopes
    )
    payload = original_input_document.get("payload", {})
    original_input = (
        payload["input"] if "input" in payload else original_input_document.get("dependencies", {})
    )
    return (
        source, graph, artifact_store, previous_outputs,
        _descendants(graph, step_id), source_steps,
        original_input,
    )


def _descendants(graph: TaskGraph, step_id: str) -> set[str]:
    affected = {step_id}
    tasks = {task.task_id: task for task in graph.tasks}
    for task_id in graph.topological_order():
        task = tasks[task_id]
        if set(task.depends_on) & affected:
            affected.add(task_id)
    return affected


def _summary(record: dict[str, Any]) -> dict[str, Any]:
    outcomes = record.get("outcomes", {})
    return {
        "run_id": record["run_id"],
        "kind": record["kind"],
        "replay_mode": record.get("replay_mode"),
        "source_run_id": record.get("source_run_id"),
        "boundary_step": record.get("boundary_step"),
        "status": record["status"],
        "created_at": record.get("created_at"),
        "duration_ms": record.get("duration_ms"),
        "executed_steps": record.get("executed_steps", []),
        "reused_steps": record.get("reused_steps", []),
        "condition_results": outcomes.get("condition_results", []),
        "selected_branch_task_ids": outcomes.get("selected_branch_task_ids", []),
    }
