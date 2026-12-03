"""Crash-boundary behavior for causal checkpoint recovery."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys

import pytest

from omniagent.artifact_store import FileArtifactStore
from omniagent.causal_ledger import CausalLedger, Event, EventKind
from omniagent.checkpoint_recovery import CausalLedgerStore, CausalRecoveryCoordinator
from omniagent.checkpoint_recovery.cli import main as recovery_report_main
from omniagent.checkpoints import CheckpointStore, TaskCheckpoint
from omniagent.checkpoints.core import task_fingerprint
from omniagent.orchestration import OrchestrationPlan, TaskSpec


def _plan() -> OrchestrationPlan:
    return OrchestrationPlan(1, "crash-run", (TaskSpec("charge", "billing"),))


@pytest.mark.parametrize(
    ("boundary", "expected"),
    [
        ("after_checkpoint", {"rerunnable": ["charge"], "reusable": []}),
        ("before_checkpoint", {"rerunnable": [], "reusable": ["charge"]}),
        ("after_completion", {"rerunnable": [], "reusable": ["charge"]}),
    ],
)
def test_process_exit_at_checkpoint_boundaries_has_stable_recovery(
    tmp_path, boundary, expected
):
    checkpoint_dir = tmp_path / "checkpoints"
    ledger_path = tmp_path / "causal.jsonl"
    digest_path = tmp_path / "digest"
    source_root = os.path.abspath("src")
    script = r"""
import os
import sys
from omniagent.causal_ledger import Event, EventKind
from omniagent.checkpoint_recovery import CausalLedgerStore, CausalRecoveryCoordinator
from omniagent.checkpoints import CheckpointStore, TaskCheckpoint
from omniagent.checkpoints.core import graph_fingerprint, task_fingerprint
from omniagent.orchestration import OrchestrationPlan, TaskSpec

checkpoint_dir, ledger_path, digest_path, boundary = sys.argv[1:]
plan = OrchestrationPlan(1, "crash-run", (TaskSpec("charge", "billing"),))
ledger = CausalLedgerStore(ledger_path)
coordinator = CausalRecoveryCoordinator(CheckpointStore(checkpoint_dir), ledger)
task = plan.tasks[0]
def commit():
    started = Event.create("crash-run", "billing", "agent", 1, EventKind.AGENT_STARTED,
                           payload={"task_id": "charge"})
    finished = Event.create(
        "crash-run", "billing", "agent", 2, EventKind.AGENT_FINISHED,
        (started.event_id,),
        {"task_id": "charge", "output": {"transaction": "tx-1"},
         "side_effect_status": "committed"},
    )
    ledger.append(started)
    ledger.append(finished)
if boundary == "before_checkpoint":
    commit()
digest = coordinator.checkpoint(
    plan,
    (TaskCheckpoint("charge", "pending", task_fingerprint(task), ()),),
    {"outputs": {}},
)
with open(digest_path, "w", encoding="ascii") as stream:
    stream.write(digest)
if boundary == "after_completion":
    commit()
os._exit(73)
"""
    environment = {**os.environ, "PYTHONPATH": source_root}
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(checkpoint_dir),
            str(ledger_path),
            str(digest_path),
            boundary,
        ],
        cwd=os.getcwd(),
        env=environment,
        check=False,
    )
    assert process.returncode == 73

    digest = digest_path.read_text(encoding="ascii")
    coordinator = CausalRecoveryCoordinator(
        CheckpointStore(checkpoint_dir), CausalLedgerStore(ledger_path)
    )
    first = coordinator.restore(digest, _plan())
    second = coordinator.restore(digest, _plan())
    assert first == second
    assert first.recovery.to_dict()["rerunnable"] == expected["rerunnable"]
    assert first.recovery.to_dict()["reusable"] == expected["reusable"]
    if boundary == "after_completion":
        assert first.state["outputs"]["charge"] == {"transaction": "tx-1"}


def test_restore_reports_a_missing_causal_checkpoint_position(tmp_path):
    plan = _plan()
    started = Event.create("crash-run", "billing", "agent", 1, EventKind.AGENT_STARTED)
    ledger = CausalLedger((started,))
    coordinator = CausalRecoveryCoordinator(CheckpointStore(tmp_path / "checkpoints"), ledger)
    task = plan.tasks[0]
    digest = coordinator.checkpoint(
        plan,
        (TaskCheckpoint("charge", "pending", task_fingerprint(task), ()),),
        {"outputs": {}},
    )

    coordinator = CausalRecoveryCoordinator(
        CheckpointStore(tmp_path / "checkpoints"), CausalLedger()
    )
    with pytest.raises(ValueError, match="causal_position_missing_frontier"):
        coordinator.restore(digest, plan)


def test_checkpointed_committed_task_without_output_requires_operator(tmp_path):
    plan = _plan()
    task = plan.tasks[0]
    coordinator = CausalRecoveryCoordinator(
        CheckpointStore(tmp_path / "checkpoints"), CausalLedger()
    )
    digest = coordinator.checkpoint(
        plan,
        (TaskCheckpoint("charge", "pending", task_fingerprint(task), ()),),
        {"outputs": {}, "committed_tasks": ["charge"]},
    )

    recovery = coordinator.restore(digest, plan).recovery

    assert recovery.rerunnable == ()
    assert recovery.operator_required == ("charge",)


def test_restore_verifies_artifact_references_before_reusing_tasks(tmp_path):
    plan = _plan()
    artifact_store = FileArtifactStore(tmp_path / "artifacts")
    reference = artifact_store.publish(
        io.BytesIO(b"durable-output"),
        media_type="application/octet-stream",
        producer_run=plan.run_id,
        provenance={"source": "charge"},
        task_id="charge",
    )
    encoded_reference = json.dumps(
        reference.to_dict(), sort_keys=True, separators=(",", ":")
    )
    task = plan.tasks[0]
    store = CheckpointStore(tmp_path / "checkpoints")
    coordinator = CausalRecoveryCoordinator(store, CausalLedger(), artifact_store)
    digest = coordinator.checkpoint(
        plan,
        (
            TaskCheckpoint(
                "charge",
                "succeeded",
                task_fingerprint(task),
                (),
                (encoded_reference,),
            ),
        ),
        {"outputs": {"charge": {"artifact": reference.digest}}},
    )
    assert coordinator.restore(digest, plan).recovery.reusable == ("charge",)

    blob = artifact_store.objects / reference.digest[7:9] / reference.digest[9:]
    blob.write_bytes(b"corrupted-output")
    recovered = coordinator.restore(digest, plan)
    assert recovered.recovery.reusable == ()
    assert recovered.recovery.rerunnable == ("charge",)
    assert any("artifact" in diagnostic for diagnostic in recovered.diagnostics)


@pytest.mark.parametrize(
    ("finished", "reason"),
    [
        (False, "ambiguous_side_effect_requires_operator"),
        (True, "committed_task_missing_output"),
    ],
)
def test_tool_effect_recovery_never_reruns_an_unresolved_or_committed_action(
    tmp_path, finished, reason
):
    plan = _plan()
    ledger = CausalLedgerStore(tmp_path / "causal.jsonl")
    coordinator = CausalRecoveryCoordinator(
        CheckpointStore(tmp_path / "checkpoints"), ledger
    )
    task = plan.tasks[0]
    digest = coordinator.checkpoint(
        plan,
        (
            TaskCheckpoint(
                "charge",
                "running",
                task_fingerprint(task),
                (),
                attempt=1,
                max_attempts=1,
            ),
        ),
        {"outputs": {}},
    )
    started = Event.create(
        plan.run_id,
        "gateway",
        "tool",
        1,
        EventKind.TOOL_STARTED,
        payload={"task_id": "charge", "idempotency_key": "charge-attempt-1"},
    )
    ledger.append(started)
    if finished:
        ledger.append(
            Event.create(
                plan.run_id,
                "gateway",
                "tool",
                2,
                EventKind.TOOL_FINISHED,
                (started.event_id,),
                {
                    "task_id": "charge",
                    "idempotency_key": "charge-attempt-1",
                    "result": {"transaction": "tx-1"},
                },
            )
        )

    first = coordinator.restore(digest, plan)
    second = coordinator.restore(digest, plan)
    assert first == second
    assert first.recovery.rerunnable == ()
    assert first.recovery.operator_required == ("charge",)
    assert first.recovery.reasons["charge"] == reason


def test_causal_recovery_report_cli_is_deterministic(tmp_path, monkeypatch, capsys):
    plan = _plan()
    checkpoint_store = CheckpointStore(tmp_path / "checkpoints")
    ledger_store = CausalLedgerStore(tmp_path / "causal.jsonl")
    task = plan.tasks[0]
    digest = CausalRecoveryCoordinator(checkpoint_store, ledger_store).checkpoint(
        plan,
        (TaskCheckpoint("charge", "pending", task_fingerprint(task), ()),),
        {"outputs": {}},
    )
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps(
            {
                "version": plan.version,
                "run_id": plan.run_id,
                "tasks": [
                    {
                        "task_id": task.task_id,
                        "agent": task.agent,
                        "depends_on": list(task.depends_on),
                        "input": task.input,
                    }
                    for task in plan.tasks
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "omniagent-recovery-report",
            digest,
            "--store",
            str(tmp_path / "checkpoints"),
            "--plan",
            str(plan_path),
            "--causal-ledger",
            str(tmp_path / "causal.jsonl"),
        ],
    )

    recovery_report_main()
    first = capsys.readouterr().out
    recovery_report_main()
    second = capsys.readouterr().out

    assert first == second
    report = json.loads(first)
    assert report["accepted"] is True
    assert report["recovery"]["rerunnable"] == ["charge"]
