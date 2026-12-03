"""Stable, content-addressed execution checkpoints."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..orchestration import OrchestrationPlan, TaskState

FORMAT_VERSION = 5
DEFAULT_MAX_PAYLOAD_BYTES = 4 * 1024 * 1024


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


@dataclass(frozen=True)
class SideEffectCheckpoint:
    """Durable disposition of externally visible work performed by a task."""

    status: str = "none"
    idempotency_key: str | None = None


@dataclass(frozen=True)
class TaskCheckpoint:
    task_id: str
    state: str
    fingerprint: str
    dependencies: tuple[str, ...]
    artifact_refs: tuple[str, ...] = ()
    attempt: int = 0
    max_attempts: int = 1
    side_effect: SideEffectCheckpoint = SideEffectCheckpoint()


@dataclass(frozen=True)
class Checkpoint:
    format_version: int
    run_id: str
    graph_fingerprint: str
    tasks: tuple[TaskCheckpoint, ...]
    event_cursor: int = 0
    state: dict[str, Any] | None = None
    pending_work: tuple[str, ...] = ()
    budget_counters: dict[str, int | float] | None = None
    tool_outcomes: dict[str, Any] | None = None
    replay_inputs: dict[str, Any] | None = None
    causal_position: int | None = None
    causal_frontier: tuple[str, ...] = ()
    causal_event_count: int = 0
    causal_digest: str | None = None

    def validate(self) -> None:
        if self.format_version != FORMAT_VERSION:
            raise ValueError(f"unsupported checkpoint format version {self.format_version}")
        if not self.run_id or not self.graph_fingerprint or not self.tasks:
            raise ValueError("checkpoint requires run_id, graph fingerprint, and tasks")
        if type(self.event_cursor) is not int or self.event_cursor < 0:
            raise ValueError("checkpoint event cursor must be a non-negative integer")
        if self.causal_position is not None and (
            type(self.causal_position) is not int or self.causal_position != self.event_cursor
        ):
            raise ValueError("causal position must match event cursor")
        if (
            type(self.causal_event_count) is not int
            or self.causal_event_count < 0
            or not isinstance(self.causal_frontier, tuple)
            or any(
                not isinstance(event_id, str)
                or re.fullmatch(r"[0-9a-f]{64}", event_id) is None
                for event_id in self.causal_frontier
            )
            or tuple(sorted(set(self.causal_frontier))) != self.causal_frontier
        ):
            raise ValueError("invalid causal checkpoint position")
        if self.causal_digest is not None and (
            not isinstance(self.causal_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", self.causal_digest) is None
        ):
            raise ValueError("invalid causal checkpoint digest")
        if self.causal_digest is None and (
            self.causal_frontier or self.causal_event_count
        ):
            raise ValueError("causal position requires a snapshot digest")
        if self.state is not None and not isinstance(self.state, dict):
            raise ValueError("checkpoint state must be an object")
        if self.tool_outcomes is not None and not isinstance(self.tool_outcomes, dict):
            raise ValueError("tool outcomes must be an object")
        if self.replay_inputs is not None and not isinstance(self.replay_inputs, dict):
            raise ValueError("replay inputs must be an object")
        if any(not isinstance(item, str) or not item for item in self.pending_work):
            raise ValueError("pending work entries must be non-empty strings")
        if self.budget_counters is not None:
            if not isinstance(self.budget_counters, dict) or any(
                not isinstance(key, str)
                or not key
                or isinstance(value, bool)
                or not isinstance(value, (int, float))
                or value < 0
                for key, value in self.budget_counters.items()
            ):
                raise ValueError("budget counters must contain non-negative numbers")
        try:
            _canonical(
                {
                    "state": self.state,
                    "budget_counters": self.budget_counters,
                    "tool_outcomes": self.tool_outcomes,
                    "replay_inputs": self.replay_inputs,
                }
            )
        except (TypeError, ValueError) as error:
            raise ValueError("checkpoint state must contain bounded JSON values") from error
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
            if task.task_id in task.dependencies:
                raise ValueError(f"task cannot depend on itself: {task.task_id}")
            if (type(task.attempt) is not int or task.attempt < 0
                    or type(task.max_attempts) is not int or task.max_attempts < 1
                    or task.attempt > task.max_attempts):
                raise ValueError(f"invalid retry status for task {task.task_id}")
            if task.side_effect.status not in {"none", "pending", "committed", "ambiguous"}:
                raise ValueError(f"invalid side-effect status for task {task.task_id}")
            if (
                task.side_effect.idempotency_key is not None
                and (
                    not isinstance(task.side_effect.idempotency_key, str)
                    or not task.side_effect.idempotency_key
                )
            ):
                raise ValueError(f"invalid side-effect key for task {task.task_id}")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return {
            "format_version": self.format_version,
            "run_id": self.run_id,
            "graph_fingerprint": self.graph_fingerprint,
            "tasks": [asdict(task) for task in self.tasks],
            "event_cursor": self.event_cursor,
            "state": self.state,
            "pending_work": list(self.pending_work),
            "budget_counters": self.budget_counters,
            "tool_outcomes": self.tool_outcomes,
            "replay_inputs": self.replay_inputs,
            "causal_position": (
                self.event_cursor if self.causal_position is None else self.causal_position
            ),
            "causal_frontier": list(self.causal_frontier),
            "causal_event_count": self.causal_event_count,
            "causal_digest": self.causal_digest,
        }

    @classmethod
    def from_dict(cls, data: Any) -> Checkpoint:
        if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
            raise ValueError("invalid checkpoint document")
        version = data.get("format_version")
        required = {
            "format_version",
            "run_id",
            "graph_fingerprint",
            "tasks",
            "event_cursor",
            "state",
        }
        v2_required = required | {"pending_work", "budget_counters"}
        v3_required = v2_required | {"tool_outcomes"}
        v4_required = v3_required | {"replay_inputs", "causal_position"}
        latest_required = v4_required | {
            "causal_frontier",
            "causal_event_count",
            "causal_digest",
        }
        task_legacy = {"task_id", "state", "fingerprint", "dependencies", "artifact_refs"}
        task_fields = task_legacy | {"attempt", "max_attempts", "side_effect"}
        if type(version) is not int:
            raise ValueError("invalid checkpoint document")
        if version > FORMAT_VERSION:
            raise ValueError(f"unsupported checkpoint format version {version}")
        data = dict(data)
        if version == 1 and set(data) == required:
            data.update(
                format_version=FORMAT_VERSION,
                pending_work=[],
                budget_counters=None,
                tool_outcomes=None,
                replay_inputs=None,
                causal_position=data["event_cursor"],
                causal_frontier=[],
                causal_event_count=0,
                causal_digest=None,
            )
        elif version == 2 and set(data) in (
            v2_required,
            v2_required | {"replay_inputs"},
            v2_required | {"causal_position"},
            v2_required | {"replay_inputs", "causal_position"},
        ):
            data.update(
                format_version=FORMAT_VERSION,
                tool_outcomes=None,
                replay_inputs=None,
                causal_position=data["event_cursor"],
                causal_frontier=[],
                causal_event_count=0,
                causal_digest=None,
            )
        elif version == 3 and set(data) == v3_required:
            data.update(
                format_version=FORMAT_VERSION,
                replay_inputs=None,
                causal_position=data["event_cursor"],
                causal_frontier=[],
                causal_event_count=0,
                causal_digest=None,
            )
        elif version == 4 and set(data) == v4_required:
            data.update(
                format_version=FORMAT_VERSION,
                causal_frontier=[],
                causal_event_count=0,
                causal_digest=None,
            )
        elif version == FORMAT_VERSION and set(data) == latest_required:
            pass
        else:
            raise ValueError("invalid checkpoint document")
        normalized = []
        for item in data["tasks"]:
            if isinstance(item, dict) and set(item) == task_legacy:
                item = {
                    **item,
                    "attempt": 0,
                    "max_attempts": 1,
                    "side_effect": {"status": "none", "idempotency_key": None},
                }
            if not isinstance(item, dict) or set(item) != task_fields:
                raise ValueError("invalid checkpoint task")
            normalized.append(item)
        data["tasks"] = normalized
        if not isinstance(data["pending_work"], list) or not all(
            isinstance(item, str) for item in data["pending_work"]
        ):
            raise ValueError("invalid pending work")
        if (
            not isinstance(data["causal_frontier"], list)
            or not all(isinstance(item, str) for item in data["causal_frontier"])
        ):
            raise ValueError("invalid causal checkpoint frontier")
        tasks = []
        valid_metadata = (
            type(data["format_version"]) is int
            and isinstance(data["run_id"], str)
            and isinstance(data["graph_fingerprint"], str)
        )
        if not valid_metadata:
            raise ValueError("invalid checkpoint metadata types")
        if data["format_version"] != FORMAT_VERSION:
            raise ValueError(f"unsupported checkpoint format version {data['format_version']}")
        if data["replay_inputs"] is not None and not isinstance(data["replay_inputs"], dict):
            raise ValueError("invalid checkpoint replay inputs")
        for item in data["tasks"]:
            if not isinstance(item, dict) or set(item) != {
                "task_id",
                "state",
                "fingerprint",
                "dependencies",
                "artifact_refs",
                "attempt",
                "max_attempts",
                "side_effect",
            }:
                raise ValueError("invalid checkpoint task")
            if (
                not isinstance(item["task_id"], str)
                or not isinstance(item["state"], str)
                or not isinstance(item["fingerprint"], str)
                or not isinstance(item["dependencies"], list)
                or not all(isinstance(value, str) for value in item["dependencies"])
                or not isinstance(item["artifact_refs"], list)
                or not all(isinstance(value, str) for value in item["artifact_refs"])
                or type(item["attempt"]) is not int
                or type(item["max_attempts"]) is not int
                or not isinstance(item["side_effect"], dict)
                or set(item["side_effect"]) != {"status", "idempotency_key"}
            ):
                raise ValueError("invalid checkpoint task field types")
            tasks.append(
                TaskCheckpoint(
                    item["task_id"],
                    item["state"],
                    item["fingerprint"],
                    tuple(item["dependencies"]),
                    tuple(item["artifact_refs"]),
                    item["attempt"],
                    item["max_attempts"],
                    SideEffectCheckpoint(**item["side_effect"]),
                )
            )
        result = cls(
            data["format_version"],
            data["run_id"],
            data["graph_fingerprint"],
            tuple(tasks),
            data["event_cursor"],
            data["state"],
            tuple(data["pending_work"]),
            data["budget_counters"],
            data["tool_outcomes"],
            data["replay_inputs"],
            data["causal_position"],
            tuple(data["causal_frontier"]),
            data["causal_event_count"],
            data["causal_digest"],
        )
        if result.causal_position == result.event_cursor:
            result = cls(**{**result.__dict__, "causal_position": None})
        result.validate()
        return result


def task_fingerprint(task: Any) -> str:
    return hashlib.sha256(
        _canonical(
            {
                "task_id": task.task_id,
                "agent": task.agent,
                "input": task.input,
                "dependencies": sorted(task.depends_on),
                "max_attempts": task.max_attempts,
                "cost": task.cost,
            }
        )
    ).hexdigest()


def graph_fingerprint(plan: OrchestrationPlan) -> str:
    return hashlib.sha256(
        _canonical(
            {
                "run_id": plan.run_id,
                "tasks": [
                    asdict(task) for task in sorted(plan.tasks, key=lambda item: item.task_id)
                ],
            }
        )
    ).hexdigest()


@dataclass(frozen=True)
class RecoveryPlan:
    reusable: tuple[str, ...]
    rerunnable: tuple[str, ...]
    blocked: tuple[str, ...]
    reasons: dict[str, str]
    operator_required: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "reusable": list(self.reusable),
            "rerunnable": list(self.rerunnable),
            "blocked": list(self.blocked),
            "reasons": self.reasons,
            "operator_required": list(self.operator_required),
        }

    @property
    def resumable(self) -> tuple[str, ...]:
        return self.reusable

    @property
    def invalidated(self) -> tuple[str, ...]:
        return self.rerunnable

    @property
    def incompatible(self) -> tuple[str, ...]:
        return self.blocked


def plan_recovery(
    checkpoint: Checkpoint, current: OrchestrationPlan, available_artifacts: set[str] | None = None
) -> RecoveryPlan:
    checkpoint.validate()
    current.validate()
    saved = {task.task_id: task for task in checkpoint.tasks}
    now = {task.task_id: task for task in current.tasks}
    blocked: dict[str, str] = {}
    operator_required: set[str] = set()
    rerunnable: set[str] = set()
    reusable: set[str] = set()
    if checkpoint.run_id != current.run_id:
        for task_id in sorted(set(saved) | set(now)):
            blocked[task_id] = "run_id_mismatch"
    for task_id in sorted(set(saved) - set(now)):
        blocked[task_id] = "task_removed"
    for task_id in sorted(set(now) - set(saved)):
        blocked[task_id] = "task_added_without_checkpoint_state"
    for task_id in sorted(set(saved) & set(now)):
        old, new = saved[task_id], now[task_id]
        if old.dependencies != tuple(new.depends_on):
            blocked[task_id] = "dependency_set_changed"
            if old.side_effect.status in {"pending", "committed", "ambiguous"}:
                operator_required.add(task_id)
        elif old.side_effect.status == "committed":
            missing_artifacts = (
                available_artifacts is not None
                and not set(old.artifact_refs) <= available_artifacts
            )
            if old.fingerprint != task_fingerprint(new):
                operator_required.add(task_id)
                blocked[task_id] = "committed_side_effect_plan_changed"
            elif missing_artifacts:
                operator_required.add(task_id)
                blocked[task_id] = "committed_side_effect_artifact_missing"
            else:
                reusable.add(task_id)
        elif old.side_effect.status in {"pending", "ambiguous"}:
            operator_required.add(task_id)
            blocked[task_id] = (
                "ambiguous_side_effect_requires_operator"
                if old.side_effect.status == "ambiguous"
                else "pending_side_effect_requires_operator"
            )
        elif old.fingerprint != task_fingerprint(new):
            rerunnable.add(task_id)
        elif old.state == TaskState.SUCCEEDED.value:
            missing_artifacts = (
                available_artifacts is not None
                and not set(old.artifact_refs) <= available_artifacts
            )
            if missing_artifacts:
                rerunnable.add(task_id)
            else:
                reusable.add(task_id)
        else:
            rerunnable.add(task_id)
    if available_artifacts is not None:
        for task_id, task in saved.items():
            if (
                task.state == TaskState.SUCCEEDED.value
                and not set(task.artifact_refs) <= available_artifacts
                and task_id in reusable
            ):
                reusable.remove(task_id)
                rerunnable.add(task_id)
    changed = True
    while changed:
        changed = False
        for task_id in tuple(reusable):
            task = now[task_id]
            if any(dep in rerunnable or dep in blocked for dep in task.depends_on):
                reusable.remove(task_id)
                saved_task = saved[task_id]
                if saved_task.side_effect.status == "committed":
                    operator_required.add(task_id)
                    blocked[task_id] = "committed_side_effect_dependency_unavailable"
                else:
                    rerunnable.add(task_id)
                changed = True
    reasons = {
        **blocked,
        **{
            task_id: "artifact_missing"
            if available_artifacts is not None
            and saved[task_id].state == TaskState.SUCCEEDED.value
            and not set(saved[task_id].artifact_refs) <= available_artifacts
            else "task_or_dependency_changed"
            for task_id in sorted(rerunnable)
        },
    }
    return RecoveryPlan(
        tuple(sorted(reusable)), tuple(sorted(rerunnable)), tuple(sorted(blocked)), reasons,
        tuple(sorted(operator_required))
    )


class CheckpointStore:
    """Filesystem checkpoint store with atomic content-addressed writes."""

    def __init__(
        self,
        root: str | Path,
        max_index_entries: int = 256,
        max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
    ):
        if max_index_entries < 1:
            raise ValueError("max_index_entries must be positive")
        if max_payload_bytes < 1:
            raise ValueError("max_payload_bytes must be positive")
        self.root = Path(root)
        self.max_index_entries = max_index_entries
        self.max_payload_bytes = max_payload_bytes
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "index.json"

    def put(self, checkpoint: Checkpoint) -> str:
        payload = _canonical(checkpoint.to_dict())
        if len(payload) > self.max_payload_bytes:
            raise ValueError("checkpoint payload exceeds configured size limit")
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
                marker = self.root / f"{digest}.commit"
                marker_fd, marker_tmp = tempfile.mkstemp(dir=self.root, prefix=".commit-")
                try:
                    with os.fdopen(marker_fd, "wb") as stream:
                        stream.write(digest.encode("ascii"))
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(marker_tmp, marker)
                finally:
                    if os.path.exists(marker_tmp):
                        os.unlink(marker_tmp)
                directory_fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                os.unlink(temporary)
        else:
            # Repair a crash after publishing the blob but before publishing its marker.
            if not (self.root / f"{digest}.commit").exists():
                marker_fd, marker_tmp = tempfile.mkstemp(dir=self.root, prefix=".commit-")
                try:
                    with os.fdopen(marker_fd, "wb") as stream:
                        stream.write(digest.encode("ascii"))
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(marker_tmp, self.root / f"{digest}.commit")
                finally:
                    if os.path.exists(marker_tmp):
                        os.unlink(marker_tmp)
                directory_fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            else:
                self._commit_marker(digest)
        self._index(digest)
        return digest

    def get(self, digest: str) -> Checkpoint:
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ValueError("invalid checkpoint digest")
        target = self.root / f"{digest}.json"
        with target.open("rb") as stream:
            payload = stream.read(self.max_payload_bytes + 1)
        if len(payload) > self.max_payload_bytes:
            raise ValueError("checkpoint payload exceeds configured size limit")
        if hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError("checkpoint content hash mismatch")
        self._commit_marker(digest)
        try:
            data = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
            raise ValueError("corrupted checkpoint content") from error
        return Checkpoint.from_dict(data)

    def _commit_marker(self, digest: str) -> None:
        marker = self.root / f"{digest}.commit"
        try:
            value = marker.read_text(encoding="ascii")
        except (FileNotFoundError, UnicodeDecodeError) as error:
            raise ValueError("checkpoint has no valid commit marker") from error
        if value != digest:
            raise ValueError("checkpoint commit marker mismatch")

    def latest(self, run_id: str) -> tuple[str, Checkpoint] | None:
        """Return newest valid checkpoint for a run; corrupt index entries are skipped."""
        try:
            entries = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        if not isinstance(entries, list) or len(entries) > self.max_index_entries:
            raise ValueError("invalid checkpoint index")
        for digest in reversed(entries):
            try:
                checkpoint = self.get(digest)
            except (ValueError, OSError):
                continue
            if checkpoint.run_id == run_id:
                return digest, checkpoint
        return None

    def _index(self, digest: str) -> None:
        try:
            index = json.loads(self.index_path.read_text(encoding="utf-8"))
            entries = index if isinstance(index, list) else []
        except (FileNotFoundError, json.JSONDecodeError):
            entries = []
        entries = [item for item in entries if item != digest]
        entries.append(digest)
        payload = _canonical(entries[-self.max_index_entries :])
        fd, temporary = tempfile.mkstemp(dir=self.root, prefix=".index-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.index_path)
            directory_fd = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
