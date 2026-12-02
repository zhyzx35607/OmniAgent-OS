"""Deterministic compatibility checks and dependency resume planning."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .model import Checkpoint, RunTask


@dataclass(frozen=True)
class RestoreDecision:
    accepted: bool
    run_id: str
    resume: tuple[str, ...]
    completed: tuple[str, ...]
    diagnostics: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "run_id": self.run_id,
            "resume": list(self.resume),
            "completed": list(self.completed),
            "diagnostics": list(self.diagnostics),
        }


def plan_restore(
    checkpoint: Checkpoint,
    *,
    run_id: str,
    graph_fingerprint: str,
    tasks: tuple[RunTask, ...] | None = None,
) -> RestoreDecision:
    checkpoint.validate()
    diagnostics = []
    if checkpoint.run_id != run_id:
        diagnostics.append("run_id_mismatch: checkpoint belongs to a different run")
    if checkpoint.graph_fingerprint != graph_fingerprint:
        diagnostics.append("graph_fingerprint_mismatch: execution graph changed")
    saved = {task.task_id: task for task in checkpoint.tasks}
    current = {task.task_id: task for task in tasks} if tasks is not None else saved
    if tasks is not None:
        if set(saved) != set(current):
            diagnostics.append("task_set_mismatch: current graph has added or removed tasks")
        for task_id in sorted(set(saved) & set(current)):
            if saved[task_id].dependencies != current[task_id].dependencies:
                diagnostics.append(f"dependency_mismatch: dependencies changed for {task_id}")
            if (
                saved[task_id].fingerprint
                and saved[task_id].fingerprint != current[task_id].fingerprint
            ):
                diagnostics.append(f"task_fingerprint_mismatch: task changed for {task_id}")
    if diagnostics:
        return RestoreDecision(
            False, run_id, (), tuple(sorted(checkpoint.completed_work)), tuple(diagnostics)
        )

    completed = set(checkpoint.completed_work)
    pending = checkpoint.pending_dependencies or {}
    resumable = []
    task_map = current
    for task_id in sorted(task_map):
        task = task_map[task_id]
        if task_id in completed:
            continue
        required = set(pending.get(task_id, task.dependencies))
        missing = required - completed
        if not missing:
            resumable.append(task_id)
    return RestoreDecision(True, run_id, tuple(resumable), tuple(sorted(completed)), ())
