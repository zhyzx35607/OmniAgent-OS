"""Typed events and reconstruction results for distributed execution traces."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class TraceEvent:
    event_id: str
    run_id: str
    task_id: str
    attempt: int
    worker_id: str
    kind: str
    timestamp: float
    parent_ids: tuple[str, ...] = ()
    payload: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        for field in ("event_id", "run_id", "task_id", "worker_id", "kind"):
            if not isinstance(getattr(self, field), str) or not getattr(self, field):
                raise ValueError(f"{field} must be a non-empty string")
        if isinstance(self.attempt, bool) or not isinstance(self.attempt, int) or self.attempt < 1:
            raise ValueError("attempt must be a positive integer")
        if isinstance(self.timestamp, bool) or not isinstance(self.timestamp, (int, float)):
            raise ValueError("timestamp must be finite and non-negative")
        if not math.isfinite(self.timestamp) or self.timestamp < 0:
            raise ValueError("timestamp must be finite and non-negative")
        if not isinstance(self.parent_ids, tuple) or any(
            not isinstance(parent, str) or not parent for parent in self.parent_ids
        ):
            raise ValueError("parent_ids must be a tuple of non-empty strings")
        if len(set(self.parent_ids)) != len(self.parent_ids):
            raise ValueError("parent_ids must be unique")
        if self.payload is not None and not isinstance(self.payload, dict):
            raise ValueError("payload must be an object")

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "attempt": self.attempt,
            "worker_id": self.worker_id,
            "kind": self.kind,
            "timestamp": self.timestamp,
            "parent_ids": list(self.parent_ids),
            "payload": self.payload or {},
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> TraceEvent:
        required = {"event_id", "run_id", "task_id", "attempt", "worker_id", "kind", "timestamp"}
        if not required <= value.keys() or value.keys() - required - {"parent_ids", "payload"}:
            raise ValueError("invalid trace event fields")
        parents = value.get("parent_ids", [])
        if not isinstance(parents, list) or any(
            not isinstance(parent, str) or not parent for parent in parents
        ):
            raise ValueError("parent_ids must be an array of non-empty strings")
        return cls(
            **{
                key: value[key]
                for key in (
                    "event_id",
                    "run_id",
                    "task_id",
                    "attempt",
                    "worker_id",
                    "kind",
                    "timestamp",
                )
            },
            parent_ids=tuple(parents),
            payload=value.get("payload", {}),
        )


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    event_id: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "event_id": self.event_id, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class TaskTiming:
    task_id: str
    critical_path: float
    blocked_time: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "critical_path": self.critical_path,
            "blocked_time": self.blocked_time,
        }


@dataclass(frozen=True, slots=True)
class Reconstruction:
    ordered_events: tuple[TraceEvent, ...]
    diagnostics: tuple[Diagnostic, ...]
    task_timings: tuple[TaskTiming, ...]
    critical_path_total: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.ordered_events[0].run_id if self.ordered_events else None,
            "event_count": len(self.ordered_events),
            "ordered_event_ids": [event.event_id for event in self.ordered_events],
            "critical_path_total": self.critical_path_total,
            "tasks": [timing.as_dict() for timing in self.task_timings],
            "diagnostics": [diagnostic.as_dict() for diagnostic in self.diagnostics],
        }


def event_json(event: TraceEvent) -> str:
    return json.dumps(event.as_dict(), sort_keys=True, separators=(",", ":"))
