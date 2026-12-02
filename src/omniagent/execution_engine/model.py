"""Validated task graphs and execution policy types.

Graph validation is deliberately deterministic: identifiers and dependency
errors are reported in sorted order, and topological order uses task IDs as a
stable tie breaker.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

GRAPH_VERSION = 1
DEFAULT_MAX_TASKS = 1_000


class TaskState(StrEnum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    TIMED_OUT = "timed_out"

    @property
    def terminal(self) -> bool:
        return self in {
            TaskState.SUCCEEDED,
            TaskState.FAILED,
            TaskState.CANCELLED,
            TaskState.SKIPPED,
            TaskState.TIMED_OUT,
        }


class FailurePolicy(StrEnum):
    """How to handle a failed task and its descendants."""

    FAIL_FAST = "fail_fast"
    CONTINUE = "continue"


class CancellationPolicy(StrEnum):
    """Which outstanding work is cancelled when execution is cancelled."""

    CANCEL_RUNNING = "cancel_running"
    CANCEL_PENDING = "cancel_pending"
    CANCEL_ALL = "cancel_all"


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    depends_on: tuple[str, ...] = ()
    required_capabilities: frozenset[str] = frozenset()
    deadline_seconds: float | None = None
    max_attempts: int = 1
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id must be a non-empty string")
        if isinstance(self.depends_on, (str, bytes)) or not all(
            isinstance(item, str) and item.strip() for item in self.depends_on
        ):
            raise ValueError(f"task {self.task_id}: depends_on must contain non-empty strings")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError(f"task {self.task_id}: duplicate dependencies")
        if isinstance(self.required_capabilities, (str, bytes)) or not all(
            isinstance(item, str) and item.strip() for item in self.required_capabilities
        ):
            raise ValueError(f"task {self.task_id}: capabilities must be non-empty strings")
        if self.deadline_seconds is not None and (
            isinstance(self.deadline_seconds, bool)
            or not isinstance(self.deadline_seconds, (int, float))
            or self.deadline_seconds <= 0
        ):
            raise ValueError(f"task {self.task_id}: deadline_seconds must be positive")
        if (
            isinstance(self.max_attempts, bool)
            or not isinstance(self.max_attempts, int)
            or self.max_attempts < 1
        ):
            raise ValueError(f"task {self.task_id}: max_attempts must be a positive integer")
        if not isinstance(self.payload, dict):
            raise ValueError(f"task {self.task_id}: payload must be an object")

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> TaskSpec:
        if not isinstance(value, dict):
            raise ValueError("each task must be an object")
        task_id = value.get("id")
        dependencies = value.get("depends_on", [])
        capabilities = value.get("required_capabilities", [])
        payload = value.get("payload", {})
        if not isinstance(dependencies, list):
            raise ValueError(f"task {task_id}: depends_on must be a list")
        if not isinstance(capabilities, list):
            raise ValueError(f"task {task_id}: required_capabilities must be a list")
        return cls(
            task_id,
            tuple(dependencies),
            frozenset(capabilities),
            value.get("deadline_seconds"),
            value.get("max_attempts", 1),
            dict(payload) if isinstance(payload, dict) else payload,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.task_id,
            "depends_on": list(self.depends_on),
            "required_capabilities": sorted(self.required_capabilities),
            "deadline_seconds": self.deadline_seconds,
            "max_attempts": self.max_attempts,
            "payload": self.payload,
        }


@dataclass(frozen=True)
class TaskGraph:
    graph_id: str
    tasks: tuple[TaskSpec, ...]
    schema_version: int = GRAPH_VERSION
    max_tasks: int = DEFAULT_MAX_TASKS

    def __post_init__(self) -> None:
        self.validate()

    @classmethod
    def from_dict(cls, value: dict[str, Any], *, max_tasks: int = DEFAULT_MAX_TASKS) -> TaskGraph:
        if not isinstance(value, dict):
            raise ValueError("graph document must be an object")
        if value.get("schema_version") != GRAPH_VERSION:
            raise ValueError(f"graph schema_version must be {GRAPH_VERSION}")
        graph_id = value.get("id")
        raw_tasks = value.get("tasks")
        if not isinstance(raw_tasks, list):
            raise ValueError("graph tasks must be a list")
        if len(raw_tasks) > max_tasks:
            raise ValueError(f"graph exceeds maximum task count ({max_tasks})")
        tasks = tuple(TaskSpec.from_dict(task) for task in raw_tasks)
        return cls(graph_id, tasks, GRAPH_VERSION, max_tasks)

    def validate(self) -> None:
        if not isinstance(self.graph_id, str) or not self.graph_id.strip():
            raise ValueError("graph id must be a non-empty string")
        if self.schema_version != GRAPH_VERSION:
            raise ValueError(f"graph schema_version must be {GRAPH_VERSION}")
        if (
            isinstance(self.max_tasks, bool)
            or not isinstance(self.max_tasks, int)
            or self.max_tasks < 0
        ):
            raise ValueError("max_tasks must be a non-negative integer")
        if len(self.tasks) > self.max_tasks:
            raise ValueError(f"graph exceeds maximum task count ({self.max_tasks})")
        if not all(isinstance(task, TaskSpec) for task in self.tasks):
            raise ValueError("graph tasks must be TaskSpec instances")
        identifiers = [task.task_id for task in self.tasks]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("duplicate task id")
        known = set(identifiers)
        missing = sorted(
            (task.task_id, dependency)
            for task in self.tasks
            for dependency in task.depends_on
            if dependency not in known
        )
        if missing:
            details = ", ".join(f"{task} -> {dependency}" for task, dependency in missing)
            raise ValueError(f"missing dependencies: {details}")
        self.topological_order()

    def topological_order(self) -> tuple[str, ...]:
        dependencies = {task.task_id: set(task.depends_on) for task in self.tasks}
        dependents = {task_id: set() for task_id in dependencies}
        for task_id, required in dependencies.items():
            for dependency in required:
                dependents[dependency].add(task_id)
        ready = sorted(task_id for task_id, required in dependencies.items() if not required)
        ordered: list[str] = []
        while ready:
            task_id = ready.pop(0)
            ordered.append(task_id)
            for dependent in sorted(dependents[task_id]):
                dependencies[dependent].remove(task_id)
                if not dependencies[dependent]:
                    ready.append(dependent)
                    ready.sort()
        if len(ordered) != len(dependencies):
            cyclic = sorted(task_id for task_id, required in dependencies.items() if required)
            raise ValueError(f"dependency cycle detected involving: {', '.join(cyclic)}")
        return tuple(ordered)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "id": self.graph_id,
            "tasks": [task.to_dict() for task in self.tasks],
        }
