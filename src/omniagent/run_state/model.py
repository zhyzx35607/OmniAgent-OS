"""Typed events, incremental state reduction, and integrity-checked snapshots."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EVENT_VERSION = 1
SNAPSHOT_VERSION = 1
KNOWN_KINDS = {"run.started", "run.completed", "run.failed", "run.cancelled",
               "run.budget_exhausted", "task.started",
               "task.completed", "task.failed", "task.cancelled", "task.late_result",
               "artifact.created", "cancellation.drain_started",
               "cancellation.drain_finished"}


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True)
class Event:
    run_id: str
    kind: str
    timestamp: float
    event_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    schema_version: int = EVENT_VERSION

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> Event:
        if not isinstance(value, dict) or value.get("schema_version") != EVENT_VERSION:
            raise ValueError(f"event schema_version must be {EVENT_VERSION}")
        run_id, kind, timestamp = value.get("run_id"), value.get("kind"), value.get("timestamp")
        event_id = value.get("event_id")
        payload = value.get("payload", {})
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id must be a non-empty string")
        if not isinstance(kind, str) or not kind:
            raise ValueError("kind must be a non-empty string")
        if not isinstance(timestamp, (int, float)) or isinstance(timestamp, bool):
            raise ValueError("timestamp must be numeric")
        if not isinstance(event_id, str) or not event_id:
            raise ValueError("event_id must be a non-empty string")
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object")
        return cls(run_id, kind, float(timestamp), event_id, dict(payload))

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": self.schema_version, "run_id": self.run_id,
                "kind": self.kind, "timestamp": self.timestamp, "event_id": self.event_id,
                "payload": self.payload}


@dataclass
class TaskState:
    task_id: str
    status: str = "pending"
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    updated_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"task_id": self.task_id, "status": self.status,
                "artifacts": self.artifacts, "error": self.error, "updated_at": self.updated_at}


@dataclass
class RunState:
    run_id: str
    status: str = "pending"
    tasks: dict[str, TaskState] = field(default_factory=dict)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    updated_at: float | None = None
    last_order: tuple[float, int, str] | None = None
    seen: dict[str, str] = field(default_factory=dict)
    outcome: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "status": self.status,
                "tasks": {key: self.tasks[key].to_dict() for key in sorted(self.tasks)},
                "artifacts": self.artifacts, "updated_at": self.updated_at,
                "last_order": list(self.last_order) if self.last_order else None,
                "seen": self.seen, "outcome": self.outcome}


class Projection:
    """Mutable incremental projection. Equal timestamps retain input arrival order."""

    def __init__(self, state: RunState | None = None) -> None:
        self.state = state
        self.diagnostics: list[dict[str, Any]] = []
        self._arrival = 0

    def apply(self, event: Event) -> bool:
        arrival = self._arrival
        self._arrival += 1
        if event.kind not in KNOWN_KINDS:
            self._diagnose("UNKNOWN_EVENT_KIND", event, f"unknown event kind {event.kind}")
            return False
        digest = hashlib.sha256(canonical_json(event.to_dict()).encode()).hexdigest()
        if self.state is not None and self.state.run_id != event.run_id:
            self._diagnose("RUN_ID_CONFLICT", event, "event run_id differs from projection")
            return False
        if self.state is not None and event.event_id in self.state.seen:
            code = ("DUPLICATE_EVENT" if self.state.seen[event.event_id] == digest
                    else "EVENT_ID_CONFLICT")
            self._diagnose(code, event, "event_id was already observed")
            return False
        if self.state is None:
            self.state = RunState(event.run_id)
        state = self.state
        order = (event.timestamp, arrival, event.event_id)
        if state.last_order is not None and event.timestamp < state.last_order[0]:
            self._diagnose("OUT_OF_ORDER_EVENT", event, "timestamp precedes the last applied event")
            return False
        task_id = event.payload.get("task_id")
        needs_task = event.kind.startswith("task.") or (
            event.kind == "artifact.created" and task_id is not None
        )
        if needs_task:
            if not isinstance(task_id, str) or not task_id:
                self._diagnose("MISSING_TASK_ID", event, "event requires a non-empty task_id")
                return False
        next_status = {"run.started": ("pending", "running"),
                       "run.completed": ("running", "completed"),
                       "run.failed": ("running", "failed"),
                       "run.cancelled": ("running", "cancelled"),
                       "run.budget_exhausted": ("running", "cancelled"),
                       "task.started": ("pending", "running"),
                       "task.completed": ("running", "completed"),
                       "task.failed": ("running", "failed"),
                       "task.cancelled": ("running", "cancelled"),
                       "task.late_result": ("cancelled", "cancelled")}
        if event.kind.startswith("run."):
            expected, target = next_status[event.kind]
            if state.status != expected:
                self._diagnose("INVALID_TRANSITION", event,
                               f"run transition {state.status} -> {target} is invalid")
                return False
            state.status = target
            if event.kind in {"run.cancelled", "run.budget_exhausted"}:
                state.outcome = {"kind": event.kind, **event.payload}
        elif event.kind.startswith("cancellation."):
            pass
        else:
            assert isinstance(task_id, str) and task_id
            task = state.tasks.setdefault(task_id, TaskState(task_id))
            if event.kind.startswith("task."):
                expected, target = next_status[event.kind]
                valid_cancel = event.kind == "task.cancelled" and task.status in {
                    "pending", "running"
                }
                valid_retry = (event.kind == "task.started" and task.status == "failed"
                               and isinstance(event.payload.get("attempt"), int)
                               and event.payload["attempt"] > 1)
                if task.status != expected and not valid_cancel and not valid_retry:
                    detail = f"task {task_id} transition {task.status} -> {target} is invalid"
                    self._diagnose("INVALID_TRANSITION", event, detail)
                    if task.status == "pending":
                        del state.tasks[task_id]
                    return False
                task.status = target
                task.updated_at = event.timestamp
                if target in {"failed", "cancelled"}:
                    task.error = str(event.payload.get("error", ""))
            elif event.kind == "artifact.created":
                artifact_id = event.payload.get("artifact_id")
                if not isinstance(artifact_id, str) or not artifact_id:
                    self._diagnose("MISSING_ARTIFACT_ID", event,
                                   "artifact.created requires artifact_id")
                    if task.status == "pending":
                        del state.tasks[task_id]
                    return False
                artifact = {key: value for key, value in event.payload.items()}
                state.artifacts.append(artifact)
                task.artifacts.append(artifact)
                task.updated_at = event.timestamp
        state.updated_at = event.timestamp
        state.last_order = order
        state.seen[event.event_id] = digest
        return True

    def _diagnose(self, code: str, event: Event, detail: str) -> None:
        self.diagnostics.append({"code": code, "event_id": event.event_id,
                                 "kind": event.kind, "detail": detail})

    def snapshot(self) -> dict[str, Any]:
        if self.state is None:
            raise ValueError("cannot snapshot an empty projection")
        state = self.state.to_dict()
        body = {"schema_version": SNAPSHOT_VERSION, "state": state}
        body["sha256"] = hashlib.sha256(canonical_json(body).encode()).hexdigest()
        return body

    @classmethod
    def from_snapshot(cls, value: dict[str, Any]) -> Projection:
        if not isinstance(value, dict) or value.get("schema_version") != SNAPSHOT_VERSION:
            raise ValueError(f"snapshot schema_version must be {SNAPSHOT_VERSION}")
        supplied = value.get("sha256")
        body = {key: item for key, item in value.items() if key != "sha256"}
        expected = hashlib.sha256(canonical_json(body).encode()).hexdigest()
        if not isinstance(supplied, str) or supplied != expected:
            raise ValueError("snapshot integrity check failed")
        raw = value.get("state")
        if not isinstance(raw, dict) or not isinstance(raw.get("run_id"), str):
            raise ValueError("snapshot state is invalid")
        tasks = {key: TaskState(item["task_id"], item["status"], list(item["artifacts"]),
                                item.get("error"), item.get("updated_at"))
                 for key, item in raw["tasks"].items()}
        last = raw.get("last_order")
        state = RunState(raw["run_id"], raw["status"], tasks, list(raw["artifacts"]),
                         raw.get("updated_at"), tuple(last) if last else None,
                         dict(raw.get("seen", {})), raw.get("outcome"))
        return cls(state)


def load_jsonl(path: str | Path) -> tuple[list[Event], list[dict[str, Any]]]:
    events, diagnostics = [], []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError as error:
        return [], [{"code": "INPUT_READ_ERROR", "detail": str(error)}]
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            events.append(Event.from_dict(json.loads(line)))
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            diagnostics.append({"code": "MALFORMED_EVENT", "line": line_number,
                                "detail": str(error)})
    return events, diagnostics
