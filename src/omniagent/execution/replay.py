"""Deterministic fault-injection scenario for lease recovery and stale workers."""

from __future__ import annotations

import json
from typing import Any

from .coordinator import LeaseCoordinator
from .store import InMemoryExecutionStore


def run_replay() -> dict[str, Any]:
    coordinator = LeaseCoordinator(InMemoryExecutionStore(), lease_seconds=5)
    task = coordinator.submit("task-1", {"operation": "add", "left": 20, "right": 22})
    coordinator.heartbeat("worker-a", 0)
    first = coordinator.acquire(task.task_id, "worker-a", 0)
    assert first is not None
    # worker-a crashes, and its delayed completion arrives after expiry and reassignment.
    second = coordinator.acquire(task.task_id, "worker-b", 5)
    assert second is not None
    stale_accepted = coordinator.complete(task.task_id, task.idempotency_key, "worker-a",
                                         first.fence, 42, 5)
    accepted = coordinator.complete(task.task_id, task.idempotency_key, "worker-b",
                                    second.fence, 42, 6)
    duplicate = coordinator.complete(task.task_id, task.idempotency_key, "worker-b",
                                     second.fence, 42, 7)
    conflicting_duplicate = coordinator.complete(task.task_id, task.idempotency_key, "worker-b",
                                                 second.fence, 43, 7)
    return {
        "events": ["submitted", "worker-a.acquired", "worker-a.crashed", "lease.expired",
                   "worker-b.acquired", "worker-a.stale_completion_rejected",
                   "worker-b.completed", "worker-b.duplicate_completion"],
        "first_fence": first.fence,
        "second_fence": second.fence,
        "stale_completion_accepted": stale_accepted,
        "completion_accepted": accepted,
        "duplicate_completion_accepted": duplicate,
        "conflicting_duplicate_accepted": conflicting_duplicate,
        "completion": coordinator.store.completion(task.task_id).encode()
        if coordinator.store.completion(task.task_id) else None,
    }


def main() -> None:
    print(json.dumps(run_replay(), sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
