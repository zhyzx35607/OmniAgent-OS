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
