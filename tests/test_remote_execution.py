import json

import pytest

from omniagent.remote_execution import Coordinator, EventLog, ResultEnvelope, TaskEnvelope
from omniagent.remote_execution.cli import replay_jsonl, run_workload
from omniagent.remote_execution.model import MAX_PAYLOAD_BYTES


class Clock:
    now = 10.0

    def __call__(self):
        return self.now


def test_expiry_restart_stale_and_idempotent_results(tmp_path):
    clock = Clock()
    path = tmp_path / "remote.jsonl"
    first = Coordinator(EventLog(path), lease_seconds=4, clock=clock)
    task = TaskEnvelope("run", "task", 1, (), {"input": 3})
    first.submit(task)
    lease_a = first.dispatch("worker-a")
    assert lease_a and lease_a.task.attempt == 1
    assert first.heartbeat("task", "worker-a", 1)
    clock.now = 15
    restarted = Coordinator(EventLog(path), lease_seconds=4, clock=clock)
    lease_b = restarted.dispatch("worker-b")
    assert lease_b and lease_b.task.attempt == 2
    assert restarted.reconcile(ResultEnvelope("run", "task", 1, "worker-a", 6)) == "stale"
    result = ResultEnvelope("run", "task", 2, "worker-b", 6)
    assert restarted.reconcile(result) == "accepted"
    assert restarted.reconcile(result) == "duplicate"
    assert restarted.reconcile(ResultEnvelope("run", "task", 2, "worker-b", 7)) == "conflict"


def test_capability_filter_and_payload_bounds():
    with pytest.raises(ValueError, match="maximum encoded size"):
        TaskEnvelope("run", "large", 1, (), {"text": "x" * MAX_PAYLOAD_BYTES})
    with pytest.raises(ValueError, match="unsupported"):
        TaskEnvelope("run", "task", 1, (), {}, version=2)
    decoded = TaskEnvelope.decode(TaskEnvelope("run", "task", 1, ("gpu",), {}).encode())
    assert decoded.required_capabilities == ("gpu",)


def test_capabilities_and_deterministic_process_recovery(tmp_path):
    clock = Clock()
    coordinator = Coordinator(EventLog(tmp_path / "capabilities.jsonl"), clock=clock)
    coordinator.submit(TaskEnvelope("run", "gpu-task", 1, ("gpu",), {}))
    assert coordinator.dispatch("cpu-worker") is None
    assert coordinator.dispatch("gpu-worker", {"gpu"}) is not None

    first = run_workload(19)
    second = run_workload(19)
    assert first.encode() == second.encode()
    replay_file = tmp_path / "summary.json"
    replay_file.write_text(first, encoding="utf-8")
    summary = replay_jsonl(replay_file)
    assert summary["completed"] == 3
    assert summary["recovered"]
    assert all(task["status"] == "completed" for task in json.loads(first)["tasks"].values())


def test_result_identity_is_scoped_and_replay_restores_attempts(tmp_path):
    clock = Clock()
    path = tmp_path / "restart.jsonl"
    coordinator = Coordinator(EventLog(path), lease_seconds=4, clock=clock)
    coordinator.submit(TaskEnvelope("run-a", "same-id", 1, (), {"value": 1}))
    lease = coordinator.dispatch("worker-a")
    assert lease is not None
    result = ResultEnvelope("run-a", "same-id", 1, "worker-a", {"value": 2})
    assert coordinator.reconcile(result) == "accepted"

    restarted = Coordinator(EventLog(path), lease_seconds=4, clock=clock)
    assert restarted.reconcile(result) == "duplicate"
    assert restarted.reconcile(
        ResultEnvelope("other-run", "same-id", 1, "worker-a", {"value": 2})
    ) == "stale"
    assert restarted.reconcile(
        ResultEnvelope("run-a", "same-id", 1, "worker-b", {"value": 2})
    ) == "conflict"


def test_replay_cli_recovers_injected_loss_byte_for_byte(tmp_path, capsys):
    from omniagent.remote_execution.cli import main

    first = run_workload(23, inject_loss=True)
    second = run_workload(23, inject_loss=True)
    assert first.encode() == second.encode()
    replay_file = tmp_path / "workload.jsonl"
    replay_file.write_text(first, encoding="utf-8")
    import sys

    previous_argv = sys.argv
    try:
        sys.argv = ["omniagent-remote-execution", "--replay", str(replay_file)]
        main()
    finally:
        sys.argv = previous_argv
    summary = json.loads(capsys.readouterr().out)
    assert summary["completed"] == 3
    assert summary["recovered"] is True


def test_decode_rejects_non_string_and_malformed_envelope_fields():
    with pytest.raises(ValueError, match="invalid or oversized"):
        TaskEnvelope.decode(b"{}")
    with pytest.raises(ValueError, match="invalid envelope version"):
        TaskEnvelope.decode(
            '{"run_id":"r","task_id":"t","attempt":1,'
            '"required_capabilities":[],"payload":{},"version":true}'
        )
