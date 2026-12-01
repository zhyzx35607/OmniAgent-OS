import json

import pytest

from omniagent.execution import (
    Completion,
    InMemoryExecutionStore,
    Lease,
    LeaseCoordinator,
    Task,
    WorkerHeartbeat,
)
from omniagent.execution.replay import run_replay
from omniagent.fair_scheduler import AdmissionConfig, FairAdmissionScheduler


@pytest.mark.parametrize(
    "record",
    [
        Task("t", {"x": 1}, "key"),
        Lease("t", "w", 1, 10.0, "key"),
        WorkerHeartbeat("w", 1.0, {}),
        Completion("t", "key", "w", 1, {"ok": True}, 2.0),
    ],
)
def test_models_round_trip_with_version(record):
    decoded = type(record).decode(record.encode())
    assert decoded == record
    assert json.loads(record.encode())["version"] == 1


def test_expiry_reassignment_fencing_and_idempotent_commit():
    store = InMemoryExecutionStore()
    coordinator = LeaseCoordinator(store, lease_seconds=5)
    task = coordinator.submit("t", {"work": "value"}, "stable-key")
    first = coordinator.acquire("t", "worker-a", 10)
    assert first and first.fence == 1
    assert coordinator.renew("t", "worker-a", first.fence, 14) is not None
    assert coordinator.acquire("t", "worker-b", 18) is None  # renewed lease expires at 19
    second = coordinator.acquire("t", "worker-b", 19)
    assert second and second.fence == 2
    assert not coordinator.complete("t", task.idempotency_key, "worker-a", 1, "stale", 19)
    assert coordinator.complete("t", task.idempotency_key, "worker-b", 2, "done", 20)
    assert coordinator.complete("t", task.idempotency_key, "worker-b", 2, "done", 20)
    assert not coordinator.complete("t", task.idempotency_key, "worker-b", 2, "other", 20)


def test_replay_is_deterministic_and_rejects_stale_completion():
    first = run_replay()
    assert first == run_replay()
    assert first["second_fence"] > first["first_fence"]
    assert first["stale_completion_accepted"] is False
    assert first["completion_accepted"] is True
    assert first["duplicate_completion_accepted"] is True
    assert first["conflicting_duplicate_accepted"] is False


def test_model_rejects_unsupported_version():
    encoded = json.dumps({"version": 9, "task_id": "t", "payload": {},
                          "idempotency_key": "k", "status": "pending", "attempts": 0,
                          "fence": 0})
    with pytest.raises(ValueError, match="unsupported execution model version"):
        Task.decode(encoded)


def test_coordinator_cancellation_and_completion_release_admission_capacity():
    scheduler = FairAdmissionScheduler(AdmissionConfig(1))
    coordinator = LeaseCoordinator(InMemoryExecutionStore())
    coordinator.admit_run(scheduler, "cancelled", "tenant", 0)
    coordinator.admit_run(scheduler, "next", "tenant", 0)
    decisions = coordinator.cancel_run(scheduler, "cancelled", 1)
    assert "next" in scheduler.running
    assert any(item["type"] == "admission" and item["run_id"] == "next" for item in decisions)
    coordinator.complete_run(scheduler, "next", 2)
    assert not scheduler.running
