"""Stable, content-addressed execution checkpoints."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..orchestration import OrchestrationPlan, TaskState

FORMAT_VERSION = 1


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


@dataclass(frozen=True)
class TaskCheckpoint:
    task_id: str
    state: str
    fingerprint: str
    dependencies: tuple[str, ...]
    artifact_refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Checkpoint:
    format_version: int
    run_id: str
    graph_fingerprint: str
    tasks: tuple[TaskCheckpoint, ...]

    def validate(self) -> None:
        if self.format_version != FORMAT_VERSION:
            raise ValueError(f"unsupported checkpoint format version {self.format_version}")
        if not self.run_id or not self.graph_fingerprint or not self.tasks:
            raise ValueError("checkpoint requires run_id, graph fingerprint, and tasks")
        task_ids = [task.task_id for task in self.tasks]
        if any(not task_id for task_id in task_ids) or len(set(task_ids)) != len(task_ids):
            raise ValueError("checkpoint task ids must be unique and non-empty")
        known = set(task_ids)
        for task in self.tasks:
            if task.state not in {state.value for state in TaskState}:
                raise ValueError(f"invalid state for task {task.task_id}: {task.state}")
            if not task.fingerprint:
                raise ValueError(f"missing fingerprint for task {task.task_id}")
            if len(set(task.dependencies)) != len(task.dependencies):
                raise ValueError(f"duplicate dependencies for task {task.task_id}")
            if set(task.dependencies) - known:
                raise ValueError(f"unknown checkpoint dependency for task {task.task_id}")
            if any(not ref for ref in task.artifact_refs):
                raise ValueError(f"empty artifact reference for task {task.task_id}")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return {"format_version": self.format_version, "run_id": self.run_id,
                "graph_fingerprint": self.graph_fingerprint,
                "tasks": [asdict(task) for task in self.tasks]}

    @classmethod
    def from_dict(cls, data: Any) -> Checkpoint:
        if not isinstance(data, dict) or set(data) != {
            "format_version", "run_id", "graph_fingerprint", "tasks"
        } or not isinstance(data["tasks"], list):
            raise ValueError("invalid checkpoint document")
        tasks = []
        for item in data["tasks"]:
            if not isinstance(item, dict) or set(item) != {
                "task_id", "state", "fingerprint", "dependencies", "artifact_refs"
            }:
                raise ValueError("invalid checkpoint task")
            tasks.append(TaskCheckpoint(item["task_id"], item["state"], item["fingerprint"],
                                        tuple(item["dependencies"]), tuple(item["artifact_refs"])))
        result = cls(data["format_version"], data["run_id"], data["graph_fingerprint"],
                     tuple(tasks))
        result.validate()
        return result


def task_fingerprint(task: Any) -> str:
    return hashlib.sha256(_canonical({"task_id": task.task_id, "agent": task.agent,
                                      "input": task.input,
                                      "dependencies": sorted(task.depends_on),
                                      "max_attempts": task.max_attempts,
                                      "cost": task.cost})).hexdigest()


def graph_fingerprint(plan: OrchestrationPlan) -> str:
    return hashlib.sha256(_canonical({"run_id": plan.run_id,
                                      "tasks": [asdict(task) for task in sorted(
                                          plan.tasks, key=lambda item: item.task_id)]})).hexdigest()


@dataclass(frozen=True)
class RecoveryPlan:
    resumable: tuple[str, ...]
    invalidated: tuple[str, ...]
    incompatible: tuple[str, ...]
    reasons: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {"resumable": list(self.resumable), "invalidated": list(self.invalidated),
                "incompatible": list(self.incompatible), "reasons": self.reasons}


def plan_recovery(checkpoint: Checkpoint, current: OrchestrationPlan) -> RecoveryPlan:
    checkpoint.validate()
    current.validate()
    saved = {task.task_id: task for task in checkpoint.tasks}
    now = {task.task_id: task for task in current.tasks}
    incompatible: dict[str, str] = {}
    invalidated: set[str] = set()
    resumable: set[str] = set()
    if checkpoint.run_id != current.run_id:
        for task_id in sorted(set(saved) | set(now)):
            incompatible[task_id] = "run_id_mismatch"
    for task_id in sorted(set(saved) - set(now)):
        incompatible[task_id] = "task_removed"
    for task_id in sorted(set(now) - set(saved)):
        incompatible[task_id] = "task_added_without_checkpoint_state"
    for task_id in sorted(set(saved) & set(now)):
        old, new = saved[task_id], now[task_id]
        if old.dependencies != tuple(new.depends_on):
            incompatible[task_id] = "dependency_set_changed"
        elif old.fingerprint != task_fingerprint(new):
            invalidated.add(task_id)
        elif old.state == TaskState.SUCCEEDED.value:
            resumable.add(task_id)
        else:
            invalidated.add(task_id)
    changed = True
    while changed:
        changed = False
        for task_id in tuple(resumable):
            task = now[task_id]
            if any(dep in invalidated or dep in incompatible for dep in task.depends_on):
                resumable.remove(task_id)
                invalidated.add(task_id)
                changed = True
    reasons = {**incompatible, **{task_id: "task_or_dependency_changed"
                                 for task_id in sorted(invalidated)}}
    return RecoveryPlan(tuple(sorted(resumable)), tuple(sorted(invalidated)),
                        tuple(sorted(incompatible)), reasons)


class CheckpointStore:
    """Filesystem checkpoint store with atomic content-addressed writes."""

    def __init__(self, root: str | Path, max_index_entries: int = 256):
        if max_index_entries < 1:
            raise ValueError("max_index_entries must be positive")
        self.root = Path(root)
        self.max_index_entries = max_index_entries
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "index.json"

    def put(self, checkpoint: Checkpoint) -> str:
        payload = _canonical(checkpoint.to_dict())
        digest = hashlib.sha256(payload).hexdigest()
        target = self.root / f"{digest}.json"
        if not target.exists():
            fd, temporary = tempfile.mkstemp(dir=self.root, prefix=".checkpoint-")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    pass
            finally:
                os.unlink(temporary)
        self._index(digest)
        return digest

    def get(self, digest: str) -> Checkpoint:
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ValueError("invalid checkpoint digest")
        payload = (self.root / f"{digest}.json").read_bytes()
        if hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError("checkpoint content hash mismatch")
        try:
            data = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("corrupted checkpoint content") from error
        return Checkpoint.from_dict(data)

    def _index(self, digest: str) -> None:
        try:
            index = json.loads(self.index_path.read_text(encoding="utf-8"))
            entries = index if isinstance(index, list) else []
        except (FileNotFoundError, json.JSONDecodeError):
            entries = []
        entries = [item for item in entries if item != digest]
        entries.append(digest)
        payload = _canonical(entries[-self.max_index_entries:])
        fd, temporary = tempfile.mkstemp(dir=self.root, prefix=".index-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.index_path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
