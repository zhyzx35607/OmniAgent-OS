"""Behavioral proof for checkpoint crash/restart semantics."""

from __future__ import annotations

import pytest

from omniagent.checkpoint_recovery.scenario import run_scenario
from omniagent.checkpoints import (
    Checkpoint,
    CheckpointStore,
    SideEffectCheckpoint,
    TaskCheckpoint,
    plan_recovery,
)
from omniagent.checkpoints.core import FORMAT_VERSION, graph_fingerprint, task_fingerprint
from omniagent.orchestration import OrchestrationPlan, TaskSpec, TaskState


def test_crash_restart_skips_committed_side_effect_and_is_deterministic(tmp_path):
    first = run_scenario(tmp_path / "first")
    second = run_scenario(tmp_path / "second")

    assert first == second
    assert first["calls"] == ["receipt"]
    assert first["committed_tasks"] == ["charge", "receipt"]
    assert first["outputs"] == {
        "charge": {"transaction": "tx-001"},
        "receipt": {"sent_for": "tx-001"},
    }
    assert first["tokens"] == 3
    assert first["cost"] == 1.0
    assert first["replay_inputs"] == {"receipt": {"template": "receipt"}}


def test_store_rejects_tampered_checkpoint_content(tmp_path):
    store = CheckpointStore(tmp_path)
    plan = run_scenario(tmp_path / "scenario")
    assert plan["checkpoint"]
    path = tmp_path / f"{plan['checkpoint']}.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="content hash"):
        store.get(plan["checkpoint"])


def test_checkpoint_document_rejects_unknown_fields():
    with pytest.raises(ValueError, match="invalid checkpoint document"):
        Checkpoint.from_dict({"format_version": 3, "tasks": [], "extra": True})


def test_previous_checkpoint_version_migrates_without_replay_inputs():
    plan = OrchestrationPlan(1, "legacy", (TaskSpec("work", "agent"),))
    task = plan.tasks[0]
    legacy = {
        "format_version": 3,
        "run_id": plan.run_id,
        "graph_fingerprint": graph_fingerprint(plan),
        "tasks": [{
            "task_id": task.task_id,
            "state": TaskState.PENDING.value,
            "fingerprint": task_fingerprint(task),
            "dependencies": [],
            "artifact_refs": [],
        }],
        "event_cursor": 0,
        "state": None,
        "pending_work": [],
        "budget_counters": None,
        "tool_outcomes": None,
    }
    recovered = Checkpoint.from_dict(legacy)
    assert recovered.replay_inputs is None


def test_ambiguous_side_effect_requires_operator_and_committed_effect_is_stable():
    plan = OrchestrationPlan(1, "effects", (TaskSpec("charge", "billing"),))
    task = plan.tasks[0]
    base = dict(format_version=FORMAT_VERSION, run_id=plan.run_id,
                graph_fingerprint=graph_fingerprint(plan))
    ambiguous = Checkpoint(
        **base,
        tasks=(TaskCheckpoint("charge", "running", task_fingerprint(task), (), attempt=1,
                              side_effect=SideEffectCheckpoint("ambiguous", "charge-1")),),
    )
    decision = plan_recovery(ambiguous, plan)
    assert decision.operator_required == ("charge",)
    assert decision.rerunnable == ()
    committed = Checkpoint(
        **base,
        tasks=(TaskCheckpoint("charge", "running", task_fingerprint(task), (), attempt=1,
                              side_effect=SideEffectCheckpoint("committed", "charge-1")),),
    )
    assert plan_recovery(committed, plan).reusable == ("charge",)
    assert plan_recovery(committed, plan).to_dict() == plan_recovery(committed, plan).to_dict()


def test_committed_task_is_not_replayed_when_dependency_output_is_unavailable():
    plan = OrchestrationPlan(
        1,
        "dependency-effect",
        (
            TaskSpec("source", "reader"),
            TaskSpec("notify", "mailer", ("source",)),
        ),
    )
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (
            TaskCheckpoint("source", "pending", task_fingerprint(plan.tasks[0]), ()),
            TaskCheckpoint(
                "notify",
                "succeeded",
                task_fingerprint(plan.tasks[1]),
                ("source",),
                side_effect=SideEffectCheckpoint("committed", "notify-1"),
            ),
        ),
    )

    recovery = plan_recovery(checkpoint, plan)

    assert recovery.rerunnable == ("source",)
    assert recovery.operator_required == ("notify",)
    assert recovery.reasons["notify"] == "committed_side_effect_dependency_unavailable"
