"""Reconcile a saved orchestration snapshot with its append-only event log."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..orchestration import OrchestrationPlan
from ..trace import EventLedger
from .core import Checkpoint, CheckpointStore, RecoveryPlan, graph_fingerprint, plan_recovery


@dataclass(frozen=True)
class RestoreResult:
    recovery: RecoveryPlan
    state: dict[str, Any]
    replayed_events: int
    diagnostics: tuple[str, ...]


class RestoreCoordinator:
    """Loads only compatible checkpoints and applies post-cursor committed events."""

    def __init__(self, store: CheckpointStore, ledger: EventLedger):
        self.store, self.ledger = store, ledger

    def restore(self, digest: str, plan: OrchestrationPlan) -> RestoreResult:
        checkpoint = self.store.get(digest)
        if checkpoint.run_id != plan.run_id:
            raise ValueError("checkpoint run identity mismatch")
        if checkpoint.graph_fingerprint != graph_fingerprint(plan):
            raise ValueError("checkpoint plan fingerprint mismatch")
        events = self.ledger.events(plan.run_id)
        if checkpoint.event_cursor and (
            not events or events[-1].sequence < checkpoint.event_cursor
        ):
            raise ValueError("stale checkpoint event cursor is beyond event log")
        if checkpoint.event_cursor and any(
            event.sequence <= checkpoint.event_cursor for event in events[1:]
        ):
            raise ValueError("event log position mismatch")
        states = dict(checkpoint.state or {})
        tasks = {item.task_id: item for item in checkpoint.tasks}
        # Completed events after the snapshot are authoritative commits. Never dispatch them again.
        for event in events:
            if event.sequence <= checkpoint.event_cursor:
                continue
            if event.kind == "task.completed":
                task_id = event.payload.get("task_id")
                if task_id in tasks:
                    states.setdefault("outputs", {})[task_id] = event.payload["output"]
                    states.setdefault("committed_tasks", []).append(task_id)
        available = set(states.get("artifact_refs", []))
        recovery = plan_recovery(checkpoint, plan, available_artifacts=available)
        committed = set(states.get("committed_tasks", []))
        rerunnable = tuple(task for task in recovery.rerunnable if task not in committed)
        recovery = RecoveryPlan(
            tuple(sorted(set(recovery.reusable) | committed)),
            rerunnable,
            recovery.blocked,
            recovery.reasons,
        )
        return RestoreResult(
            recovery,
            states,
            len(events),
            (f"restored_cursor={checkpoint.event_cursor}", f"event_log_length={len(events)}"),
        )

    def checkpoint(self, plan: OrchestrationPlan, tasks: tuple, state: dict[str, Any]) -> str:
        events = self.ledger.events(plan.run_id)
        checkpoint = Checkpoint(
            1,
            plan.run_id,
            graph_fingerprint(plan),
            tuple(tasks),
            max((event.sequence for event in events), default=0),
            state,
        )
        return self.store.put(checkpoint)
