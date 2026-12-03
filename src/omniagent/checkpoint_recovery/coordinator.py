"""Checkpoint creation and recovery against the causal run ledger."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from typing import Any

from ..artifact_store import (
    ArtifactRef,
    ArtifactStoreError,
    FileArtifactStore,
)
from ..causal_ledger import CausalLedger, EventKind
from ..checkpoints import (
    Checkpoint,
    CheckpointStore,
    RecoveryPlan,
    RestoreResult,
    SideEffectCheckpoint,
    TaskCheckpoint,
    plan_recovery,
)
from ..checkpoints.core import FORMAT_VERSION, graph_fingerprint, task_fingerprint
from ..orchestration import OrchestrationPlan, TaskState
from .ledger_store import CausalLedgerStore
from .position import CausalPosition, capture_causal_position, events_at_position


class CausalRecoveryCoordinator:
    """Create and restore checkpoints bound to a validated causal-ledger position.

    Causal agent_finished events with task_id and output record completed tasks.
    Causal tool_started and tool_finished events use task_id and may use
    idempotency_key or operation_id to correlate external actions.
    """

    def __init__(
        self,
        store: CheckpointStore,
        ledger: CausalLedger | CausalLedgerStore,
        artifact_store: FileArtifactStore | None = None,
    ) -> None:
        self.store = store
        self.ledger = ledger
        self.artifact_store = artifact_store

    def checkpoint(
        self,
        plan: OrchestrationPlan,
        tasks: tuple[TaskCheckpoint, ...],
        state: dict[str, Any],
        *,
        pending_work: tuple[str, ...] = (),
        budget_counters: dict[str, int | float] | None = None,
        tool_outcomes: dict[str, Any] | None = None,
        replay_inputs: dict[str, Any] | None = None,
    ) -> str:
        """Atomically save task state and the current causal frontier."""
        plan.validate()
        tasks = tuple(tasks)
        plan_tasks = {task.task_id: task for task in plan.tasks}
        checkpoint_tasks = {task.task_id: task for task in tasks}
        if set(plan_tasks) != set(checkpoint_tasks):
            raise ValueError("checkpoint task set does not match the plan")
        for task_id, plan_task in plan_tasks.items():
            checkpoint_task = checkpoint_tasks[task_id]
            if (
                checkpoint_task.fingerprint != task_fingerprint(plan_task)
                or checkpoint_task.dependencies != tuple(plan_task.depends_on)
                or checkpoint_task.max_attempts != plan_task.max_attempts
            ):
                raise ValueError(f"checkpoint task metadata does not match the plan: {task_id}")
        ledger = self._load_ledger()
        position = capture_causal_position(ledger, plan.run_id)
        checkpoint = Checkpoint(
            FORMAT_VERSION,
            plan.run_id,
            graph_fingerprint(plan),
            tuple(tasks),
            state=state,
            pending_work=pending_work,
            budget_counters=budget_counters,
            tool_outcomes=tool_outcomes,
            replay_inputs=replay_inputs,
            causal_position=0,
            causal_frontier=position.frontier_event_ids,
            causal_event_count=position.event_count,
            causal_digest=position.snapshot_digest,
        )
        return self.store.put(checkpoint)

    def restore(self, digest: str, plan: OrchestrationPlan) -> RestoreResult:
        """Verify checkpoint, ledger boundary and artifacts before returning resume state."""
        plan.validate()
        checkpoint = self.store.get(digest)
        if checkpoint.run_id != plan.run_id:
            raise ValueError("checkpoint run identity mismatch")
        if checkpoint.graph_fingerprint != graph_fingerprint(plan):
            raise ValueError("checkpoint plan fingerprint mismatch")
        if checkpoint.causal_digest is None:
            raise ValueError("checkpoint has no verified causal-ledger position")

        position = CausalPosition(
            plan.run_id,
            checkpoint.causal_frontier,
            checkpoint.causal_event_count,
            checkpoint.causal_digest,
        )
        ledger = self._load_ledger()
        snapshot_events = events_at_position(position, ledger, plan.run_id)
        snapshot_ids = {event.event_id for event in snapshot_events}
        run_events = ledger.causal_order(plan.run_id)
        post_checkpoint = tuple(event for event in run_events if event.event_id not in snapshot_ids)

        state = dict(checkpoint.state or {})
        outputs = state.get("outputs", {})
        if not isinstance(outputs, dict):
            raise ValueError("checkpoint outputs state must be an object")
        outputs = dict(outputs)
        known_task_ids = {task.task_id for task in checkpoint.tasks}
        if set(outputs) - known_task_ids:
            raise ValueError("checkpoint outputs contain an unknown task")
        state["outputs"] = outputs
        state["pending_work"] = list(checkpoint.pending_work)
        state["budget_counters"] = dict(checkpoint.budget_counters or {})
        state["replay_inputs"] = dict(checkpoint.replay_inputs or {})
        state["tool_outcomes"] = dict(checkpoint.tool_outcomes or {})
        state["checkpoint_event_cursor"] = 0
        committed_tasks = state.get("committed_tasks", [])
        if not isinstance(committed_tasks, list) or not all(
            isinstance(task_id, str) for task_id in committed_tasks
        ):
            raise ValueError("checkpoint committed tasks must be a list of task ids")
        if set(committed_tasks) - known_task_ids:
            raise ValueError("checkpoint committed tasks contain an unknown task")
        state["committed_tasks"] = list(committed_tasks)
        state.setdefault(
            "artifact_refs",
            sorted({ref for task in checkpoint.tasks for ref in task.artifact_refs}),
        )

        checkpoint_tasks = {task.task_id: task for task in checkpoint.tasks}
        for task_id in set(committed_tasks) | set(outputs):
            checkpoint_tasks[task_id] = replace(
                checkpoint_tasks[task_id],
                state=TaskState.SUCCEEDED.value,
                side_effect=(
                    SideEffectCheckpoint(
                        "committed", checkpoint_tasks[task_id].side_effect.idempotency_key
                    )
                    if task_id in committed_tasks
                    else checkpoint_tasks[task_id].side_effect
                ),
            )
        completions: dict[str, dict[str, Any]] = {}
        effect_starts: dict[str, list[str | None]] = {}
        effect_finishes: dict[str, list[str | None]] = {}
        diagnostics: list[str] = []
        for event in run_events:
            payload = event.to_dict()["payload"]
            task_id = payload.get("task_id")
            if event.kind in {EventKind.TOOL_STARTED, EventKind.TOOL_FINISHED} and (
                not isinstance(task_id, str) or task_id not in known_task_ids
            ):
                if event.kind == EventKind.TOOL_STARTED:
                    diagnostics.append(f"unattributed_side_effect_start:{event.event_id}")
                else:
                    diagnostics.append(f"unattributed_side_effect_finish:{event.event_id}")
                continue
            if not isinstance(task_id, str) or task_id not in known_task_ids:
                continue
            if event.kind == EventKind.AGENT_FINISHED and payload.get("success", True):
                output = payload.get("output")
                if not isinstance(output, dict):
                    diagnostics.append(f"committed_task_missing_output:{task_id}")
                    continue
                if task_id in completions:
                    diagnostics.append(f"duplicate_committed_task:{task_id}")
                    continue
                if task_id in outputs and outputs[task_id] != output:
                    diagnostics.append(f"checkpoint_output_conflict:{task_id}")
                    continue
                completions[task_id] = output
            elif event.kind == EventKind.TOOL_STARTED:
                key = payload.get("idempotency_key") or payload.get("operation_id")
                effect_starts.setdefault(task_id, []).append(key if isinstance(key, str) else None)
            elif event.kind == EventKind.TOOL_FINISHED:
                key = payload.get("idempotency_key") or payload.get("operation_id")
                effect_finishes.setdefault(task_id, []).append(
                    key if isinstance(key, str) else None
                )
                if isinstance(key, str) and key:
                    if key in state["tool_outcomes"]:
                        if state["tool_outcomes"][key] != payload.get("result"):
                            diagnostics.append(f"conflicting_tool_result:{task_id}")
                    else:
                        state["tool_outcomes"][key] = payload.get("result")

        updated_tasks = []
        for task in checkpoint.tasks:
            task = checkpoint_tasks[task.task_id]
            task_id = task.task_id
            starts = effect_starts.get(task_id, [])
            finishes = effect_finishes.get(task_id, [])
            unmatched_start = any(
                start_count > Counter(finishes).get(key, 0)
                for key, start_count in Counter(starts).items()
            )
            if unmatched_start:
                updated_tasks.append(
                    replace(
                        task,
                        side_effect=SideEffectCheckpoint(
                            "ambiguous", task.side_effect.idempotency_key
                        ),
                    )
                )
            elif task_id in completions:
                outputs[task_id] = completions[task_id]
                state["committed_tasks"] = sorted(
                    set(state.get("committed_tasks", ())) | {task_id}
                )
                updated_tasks.append(
                    replace(
                        task,
                        state=TaskState.SUCCEEDED.value,
                        side_effect=SideEffectCheckpoint(
                            "committed", task.side_effect.idempotency_key
                        ),
                    )
                )
            elif finishes:
                updated_tasks.append(
                    replace(
                        task,
                        side_effect=SideEffectCheckpoint(
                            "committed", task.side_effect.idempotency_key
                        ),
                    )
                )
            else:
                updated_tasks.append(task)
        if any(item.startswith("unattributed_side_effect_") for item in diagnostics):
            updated_tasks = [
                replace(
                    task,
                    side_effect=SideEffectCheckpoint(
                        "ambiguous", task.side_effect.idempotency_key
                    ),
                )
                if task.state != TaskState.SUCCEEDED.value and task.side_effect.status == "none"
                else task
                for task in updated_tasks
            ]
        missing_outputs = {
            item.partition(":")[2]
            for item in diagnostics
            if item.startswith("committed_task_missing_output:")
        }
        if missing_outputs:
            for task_id in missing_outputs:
                checkpoint_tasks[task_id] = replace(
                    checkpoint_tasks[task_id],
                    side_effect=SideEffectCheckpoint(
                        "ambiguous", checkpoint_tasks[task_id].side_effect.idempotency_key
                    )
                )
            updated_tasks = [checkpoint_tasks[task.task_id] for task in updated_tasks]

        available_artifacts, artifact_diagnostics = self._verify_artifacts(checkpoint.tasks)
        diagnostics.extend(artifact_diagnostics)
        planning_checkpoint = replace(checkpoint, tasks=tuple(updated_tasks))
        recovery = plan_recovery(
            planning_checkpoint,
            plan,
            available_artifacts=available_artifacts,
        )
        recovery = self._require_outputs(recovery, state["outputs"], planning_checkpoint)
        if diagnostics:
            recovery = self._apply_diagnostics(recovery, diagnostics, planning_checkpoint)
        state["outputs"] = {
            task_id: output
            for task_id, output in outputs.items()
            if task_id in recovery.reusable
        }
        state["committed_tasks"] = list(recovery.reusable)
        return RestoreResult(
            recovery,
            state,
            len(post_checkpoint),
            tuple(sorted(diagnostics))
            + (
                f"restored_causal_events={len(snapshot_events)}",
                f"ledger_event_count={len(run_events)}",
            ),
        )

    def report(self, digest: str, plan: OrchestrationPlan) -> dict[str, Any]:
        """Return a deterministic machine-readable decision report."""
        try:
            restored = self.restore(digest, plan)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
            return {"accepted": False, "diagnostics": [str(error)]}
        return {
            "accepted": True,
            "recovery": restored.recovery.to_dict(),
            "replayed_events": restored.replayed_events,
            "diagnostics": list(restored.diagnostics),
        }

    def _load_ledger(self) -> CausalLedger:
        if isinstance(self.ledger, CausalLedgerStore):
            return self.ledger.load()
        if isinstance(self.ledger, CausalLedger):
            return self.ledger
        raise TypeError("ledger must be a CausalLedger or CausalLedgerStore")

    def _verify_artifacts(
        self, tasks: tuple[TaskCheckpoint, ...]
    ) -> tuple[set[str], list[str]]:
        available: set[str] = set()
        diagnostics: list[str] = []
        for task in tasks:
            for raw_reference in task.artifact_refs:
                try:
                    if self.artifact_store is None:
                        raise ArtifactStoreError("artifact store is required")
                    if raw_reference.startswith("sha256:"):
                        self.artifact_store.verify(raw_reference)
                    else:
                        reference_data = json.loads(raw_reference)
                        reference = ArtifactRef.from_dict(reference_data)
                        for _ in self.artifact_store.open(reference):
                            pass
                    available.add(raw_reference)
                except (ArtifactStoreError, OSError, ValueError, TypeError, json.JSONDecodeError):
                    diagnostics.append(f"artifact_verification_failed:{task.task_id}:{raw_reference}")
        return available, diagnostics

    @staticmethod
    def _require_outputs(
        recovery: RecoveryPlan,
        outputs: dict[str, Any],
        checkpoint: Checkpoint,
    ) -> RecoveryPlan:
        missing = {
            task_id
            for task_id in recovery.reusable
            if task_id not in outputs
        }
        if not missing:
            return recovery
        tasks = {task.task_id: task for task in checkpoint.tasks}
        operator_required = set(recovery.operator_required)
        rerunnable = set(recovery.rerunnable)
        blocked = set(recovery.blocked)
        reasons = dict(recovery.reasons)
        reusable = set(recovery.reusable)
        for task_id in missing:
            reusable.discard(task_id)
            if tasks[task_id].side_effect.status == "committed":
                operator_required.add(task_id)
                blocked.add(task_id)
                reasons[task_id] = "committed_task_missing_output"
            else:
                rerunnable.add(task_id)
                reasons[task_id] = "task_output_missing"
        return RecoveryPlan(
            tuple(sorted(reusable)),
            tuple(sorted(rerunnable - operator_required)),
            tuple(sorted(blocked)),
            reasons,
            tuple(sorted(operator_required)),
        )

    @staticmethod
    def _apply_diagnostics(
        recovery: RecoveryPlan,
        diagnostics: list[str],
        checkpoint: Checkpoint,
    ) -> RecoveryPlan:
        tasks = {task.task_id: task for task in checkpoint.tasks}
        operator_required = set(recovery.operator_required)
        rerunnable = set(recovery.rerunnable)
        blocked = set(recovery.blocked)
        reusable = set(recovery.reusable)
        reasons = dict(recovery.reasons)
        affected: set[str] = set()
        for diagnostic in diagnostics:
            for task_id in tasks:
                task_diagnostics = {
                    f"committed_task_missing_output:{task_id}",
                    f"duplicate_committed_task:{task_id}",
                    f"checkpoint_output_conflict:{task_id}",
                    f"conflicting_tool_result:{task_id}",
                }
                if diagnostic in task_diagnostics:
                    affected.add(task_id)
        if any(item.startswith("unattributed_side_effect_") for item in diagnostics):
            affected.update(recovery.rerunnable)
        for task_id in affected:
            reusable.discard(task_id)
            rerunnable.discard(task_id)
            operator_required.add(task_id)
            blocked.add(task_id)
            reasons[task_id] = "recovery_diagnostic_requires_operator"
        return RecoveryPlan(
            tuple(sorted(reusable)),
            tuple(sorted(rerunnable)),
            tuple(sorted(blocked)),
            reasons,
            tuple(sorted(operator_required)),
        )
