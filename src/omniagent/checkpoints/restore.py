"""Reconcile a saved orchestration snapshot with its append-only event log."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ..artifact_store import ArtifactRef, FileArtifactStore
from ..orchestration import OrchestrationPlan
from ..trace import EventLedger
from .core import (
    FORMAT_VERSION,
    Checkpoint,
    CheckpointStore,
    RecoveryPlan,
    graph_fingerprint,
    plan_recovery,
)


@dataclass(frozen=True)
class RestoreResult:
    recovery: RecoveryPlan
    state: dict[str, Any]
    replayed_events: int
    diagnostics: tuple[str, ...]


class RestoreCoordinator:
    """Loads only compatible checkpoints and applies post-cursor committed events."""

    def __init__(self, store: CheckpointStore, ledger: EventLedger,
                 artifact_store: FileArtifactStore | None = None):
        self.store, self.ledger, self.artifact_store = store, ledger, artifact_store

    def restore(self, digest: str, plan: OrchestrationPlan) -> RestoreResult:
        checkpoint = self.store.get(digest)
        if checkpoint.causal_digest is not None:
            raise ValueError("checkpoint requires causal-ledger recovery")
        if checkpoint.run_id != plan.run_id:
            raise ValueError("checkpoint run identity mismatch")
        if checkpoint.graph_fingerprint != graph_fingerprint(plan):
            raise ValueError("checkpoint plan fingerprint mismatch")
        if checkpoint.causal_position not in (None, checkpoint.event_cursor):
            raise ValueError("checkpoint causal position mismatch")
        events = self.ledger.events(plan.run_id)
        if checkpoint.event_cursor and not any(
            event.sequence == checkpoint.event_cursor for event in events
        ):
            all_events = self.ledger.events()
            if any(event.sequence == checkpoint.event_cursor for event in all_events):
                raise ValueError("checkpoint event cursor belongs to a different run")
            if not all_events or all_events[-1].sequence < checkpoint.event_cursor:
                raise ValueError("stale checkpoint event cursor is beyond event log")
            raise ValueError("checkpoint event cursor does not identify an event")
        if any(
            left.sequence >= right.sequence for left, right in zip(events, events[1:], strict=False)
        ):
            raise ValueError("event log sequence is not strictly increasing")
        if checkpoint.event_cursor and events[-1].sequence < checkpoint.event_cursor:
            raise ValueError("stale checkpoint event cursor is beyond event log")
        states = dict(checkpoint.state or {})
        outputs = states.get("outputs", {})
        if not isinstance(outputs, dict):
            raise ValueError("checkpoint outputs state must be an object")
        if any(task_id not in {task.task_id for task in checkpoint.tasks} for task_id in outputs):
            raise ValueError("checkpoint outputs contain an unknown task")
        states["pending_work"] = list(checkpoint.pending_work)
        states["budget_counters"] = dict(checkpoint.budget_counters or {})
        states["replay_inputs"] = dict(checkpoint.replay_inputs or {})
        # The snapshot cursor is a commit boundary. The supervisor receives totals at
        # that boundary and must only apply trace events written after it.
        states["checkpoint_event_cursor"] = checkpoint.event_cursor
        states.setdefault(
            "artifact_refs",
            sorted({ref for task in checkpoint.tasks for ref in task.artifact_refs}),
        )
        tool_outcomes = dict(checkpoint.tool_outcomes or {})
        replayed_tool_keys: set[str] = set()
        tasks = {item.task_id: item for item in checkpoint.tasks}
        committed_after_cursor: set[str] = set()
        # Completed events after the snapshot are authoritative commits. Never dispatch them again.
        for event in events:
            if event.sequence <= checkpoint.event_cursor:
                continue
            if event.kind == "task.completed":
                task_id = event.payload.get("task_id")
                if task_id in tasks:
                    if task_id in committed_after_cursor:
                        raise ValueError(f"duplicate committed task event for {task_id}")
                    committed_after_cursor.add(task_id)
                    outputs = states.setdefault("outputs", {})
                    if not isinstance(outputs, dict) or "output" not in event.payload:
                        raise ValueError("committed task event has no valid output")
                    outputs[task_id] = event.payload["output"]
                    counters = states["budget_counters"]
                    for name in ("tokens", "cost"):
                        amount = event.payload.get(name, 0)
                        if isinstance(amount, (int, float)) and not isinstance(amount, bool):
                            counters[name] = counters.get(name, 0) + amount
            elif event.kind in {"tool.completed", "tool.succeeded"}:
                key = event.payload.get("idempotency_key") or event.payload.get("invocation_id")
                if isinstance(key, str) and key:
                    if key in replayed_tool_keys:
                        raise ValueError(f"duplicate committed tool event for {key}")
                    # The snapshot may already contain an outcome committed before its
                    # cursor. A later duplicate event is harmless only when identical.
                    if key in tool_outcomes and tool_outcomes[key] != event.payload.get("result"):
                        raise ValueError(f"conflicting committed tool event for {key}")
                    tool_outcomes[key] = event.payload.get("result")
                    replayed_tool_keys.add(key)
        states["tool_outcomes"] = tool_outcomes
        committed = set(states.get("committed_tasks", [])) | committed_after_cursor
        states["committed_tasks"] = sorted(committed)
        available = set(states.get("artifact_refs", []))
        if self.artifact_store is not None:
            for task in checkpoint.tasks:
                for raw_reference in task.artifact_refs:
                    if raw_reference.startswith("sha256:"):
                        self.artifact_store.verify(raw_reference)
                    else:
                        try:
                            reference_data = json.loads(raw_reference)
                        except json.JSONDecodeError as error:
                            raise ValueError("invalid checkpoint artifact reference") from error
                        reference = ArtifactRef.from_dict(reference_data)
                        for _ in self.artifact_store.open(reference):
                            pass
                    available.add(raw_reference)
        recovery = plan_recovery(checkpoint, plan, available_artifacts=available)
        committed_outputs = states.get("outputs", {})
        reusable_with_output = set(recovery.reusable) & set(committed_outputs)
        missing_output = set(recovery.reusable) - reusable_with_output
        rerunnable_set = set(recovery.rerunnable) | missing_output
        rerunnable = tuple(task for task in sorted(rerunnable_set) if task not in committed)
        operator_required = set(recovery.operator_required)
        blocked = set(recovery.blocked)
        for task_id in committed:
            if task_id in tasks and task_id not in committed_outputs:
                operator_required.add(task_id)
                blocked.add(task_id)
        reasons = dict(recovery.reasons)
        reasons.update({task_id: "committed_event_missing_output"
                        for task_id in operator_required if task_id not in recovery.reasons})
        recovery = RecoveryPlan(
            tuple(sorted(reusable_with_output | (committed & set(committed_outputs)))),
            tuple(task for task in rerunnable if task not in operator_required),
            tuple(sorted(blocked)),
            reasons,
            tuple(sorted(operator_required)),
        )
        states["outputs"] = {
            task_id: output
            for task_id, output in committed_outputs.items()
            if task_id in recovery.reusable and task_id not in recovery.blocked
        }
        states["committed_tasks"] = list(recovery.reusable)
        return RestoreResult(
            recovery,
            states,
            sum(event.sequence > checkpoint.event_cursor for event in events),
            (f"restored_cursor={checkpoint.event_cursor}", f"event_log_length={len(events)}"),
        )

    def checkpoint(
        self,
        plan: OrchestrationPlan,
        tasks: tuple,
        state: dict[str, Any],
        *,
        pending_work: tuple[str, ...] = (),
        budget_counters: dict[str, int | float] | None = None,
        tool_outcomes: dict[str, Any] | None = None,
        replay_inputs: dict[str, Any] | None = None,
    ) -> str:
        events = self.ledger.events(plan.run_id)
        checkpoint = Checkpoint(
            FORMAT_VERSION,
            plan.run_id,
            graph_fingerprint(plan),
            tuple(tasks),
            max((event.sequence for event in events), default=0),
            state,
            pending_work,
            budget_counters,
            tool_outcomes,
            replay_inputs,
            max((event.sequence for event in events), default=0),
        )
        return self.store.put(checkpoint)

    def resume(
        self,
        digest: str,
        plan: OrchestrationPlan,
        agents: dict,
        *,
        policy=None,
    ) -> dict[str, Any]:
        """Restore committed state and execute only work not committed in the trace."""
        from ..orchestration import Supervisor

        restored = self.restore(digest, plan)
        if restored.recovery.blocked:
            raise ValueError("checkpoint contains incompatible tasks")
        return Supervisor(
            plan,
            agents,
            self.ledger.sqlite_path,
            policy=policy,
            initial_state=restored.state,
        ).run()
