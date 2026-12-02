"""Typed, versioned run checkpoint records."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any

CURRENT_SCHEMA_VERSION = 1
MAX_DOCUMENT_BYTES = 4 * 1024 * 1024


def canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("checkpoint data must be finite JSON values") from error


@dataclass(frozen=True)
class RunTask:
    task_id: str
    dependencies: tuple[str, ...] = ()
    status: str = "pending"
    fingerprint: str = ""

    def validate(self) -> None:
        if not self.task_id or self.status not in {"pending", "running", "succeeded", "failed"}:
            raise ValueError("task requires an id and a valid status")
        if (
            len(set(self.dependencies)) != len(self.dependencies)
            or self.task_id in self.dependencies
        ):
            raise ValueError(f"invalid dependencies for task {self.task_id}")
        if any(not isinstance(dep, str) or not dep for dep in self.dependencies):
            raise ValueError(f"invalid dependencies for task {self.task_id}")
        if not isinstance(self.fingerprint, str):
            raise ValueError(f"invalid fingerprint for task {self.task_id}")


@dataclass(frozen=True)
class Checkpoint:
    run_id: str
    graph_fingerprint: str
    tasks: tuple[RunTask, ...]
    agent_state: dict[str, Any]
    schema_version: int = CURRENT_SCHEMA_VERSION
    completed_work: tuple[str, ...] = ()
    pending_dependencies: dict[str, tuple[str, ...]] | None = None
    event_cursor: int = 0

    def validate(self) -> None:
        if self.schema_version != CURRENT_SCHEMA_VERSION:
            raise ValueError(f"unsupported checkpoint schema version {self.schema_version}")
        if not self.run_id or not self.graph_fingerprint:
            raise ValueError("checkpoint requires run_id and graph_fingerprint")
        if type(self.event_cursor) is not int or self.event_cursor < 0:
            raise ValueError("event_cursor must be a non-negative integer")
        if not isinstance(self.agent_state, dict):
            raise ValueError("agent_state must be an object")
        task_ids = [task.task_id for task in self.tasks]
        if not task_ids or len(set(task_ids)) != len(task_ids):
            raise ValueError("checkpoint tasks must be non-empty and unique")
        known = set(task_ids)
        for task in self.tasks:
            task.validate()
            if set(task.dependencies) - known:
                raise ValueError(f"unknown dependency for task {task.task_id}")
        if (
            len(set(self.completed_work)) != len(self.completed_work)
            or set(self.completed_work) - known
        ):
            raise ValueError("completed_work must contain unique known task ids")
        pending = self.pending_dependencies or {}
        if set(pending) - known or any(set(deps) - known for deps in pending.values()):
            raise ValueError("pending dependencies reference unknown tasks")
        canonical_json(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "graph_fingerprint": self.graph_fingerprint,
            "tasks": [
                {**asdict(task), "dependencies": list(task.dependencies)} for task in self.tasks
            ],
            "completed_work": list(self.completed_work),
            "pending_dependencies": {
                key: list(value) for key, value in sorted((self.pending_dependencies or {}).items())
            },
            "agent_state": self.agent_state,
            "event_cursor": self.event_cursor,
        }

    @classmethod
    def from_dict(cls, document: Any) -> Checkpoint:
        migrated = migrate_document(document)
        if not isinstance(migrated, dict) or set(migrated) != {
            "schema_version", "run_id", "graph_fingerprint", "tasks", "completed_work",
            "pending_dependencies", "agent_state", "event_cursor",
        }:
            raise ValueError("invalid checkpoint document fields")
        if not isinstance(migrated["tasks"], list):
            raise ValueError("tasks must be a list")
        tasks = []
        for raw in migrated["tasks"]:
            if not isinstance(raw, dict) or set(raw) != {
                "task_id", "dependencies", "status", "fingerprint"
            }:
                raise ValueError("invalid checkpoint task fields")
            if not isinstance(raw["dependencies"], list) or not all(
                isinstance(item, str) for item in raw["dependencies"]
            ):
                raise ValueError("task dependencies must be strings")
            tasks.append(
                RunTask(
                    raw["task_id"], tuple(raw["dependencies"]), raw["status"],
                    raw["fingerprint"],
                )
            )
        pending = migrated["pending_dependencies"]
        if not isinstance(pending, dict) or any(
            not isinstance(key, str) or not isinstance(value, list)
            or not all(isinstance(item, str) for item in value) for key, value in pending.items()
        ):
            raise ValueError("pending_dependencies must map task ids to string lists")
        completed = migrated["completed_work"]
        if not isinstance(completed, list) or not all(isinstance(item, str) for item in completed):
            raise ValueError("completed_work must be a string list")
        result = cls(
            migrated["run_id"], migrated["graph_fingerprint"], tuple(tasks),
            migrated["agent_state"], migrated["schema_version"], tuple(completed),
            {key: tuple(value) for key, value in pending.items()}, migrated["event_cursor"],
        )
        result.validate()
        return result


def migrate_document(document: Any) -> dict[str, Any]:
    """Upgrade supported persisted document versions to the current schema."""
    if not isinstance(document, dict):
        raise ValueError("checkpoint document must be an object")
    version = document.get("schema_version")
    if type(version) is not int:
        raise ValueError("checkpoint schema_version must be an integer")
    current = dict(document)
    if version == 0:
        current.setdefault("completed_work", [])
        current.setdefault("pending_dependencies", {})
        current.setdefault("event_cursor", 0)
        current["schema_version"] = 1
    elif version > CURRENT_SCHEMA_VERSION:
        raise ValueError(f"unsupported checkpoint schema version {version}")
    elif version != CURRENT_SCHEMA_VERSION:
        raise ValueError(f"unsupported checkpoint schema version {version}")
    return current


def document_digest(document: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(document)).hexdigest()
