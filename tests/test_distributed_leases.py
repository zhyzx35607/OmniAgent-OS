import json

import pytest

from omniagent.distributed_leases import Scheduler, TaskStatus, replay
from omniagent.distributed_leases.cli import render_jsonl


def test_expiry_fences_stale_worker_and_replay_restores_state():
    scheduler = Scheduler(lease_seconds=3)
    scheduler.submit("a", {"job": 1}, 0)
    first = scheduler.claim("slow", 0)
    assert first is not None
    assert scheduler.complete("a", "slow", first.token.value, "late", 3) is False
    second = scheduler.claim("fast", 3)
    assert second is not None and second.token.value == first.token.value + 1
    assert scheduler.complete("a", "slow", first.token.value, "stale", 3) is False
    assert scheduler.complete("a", "fast", second.token.value, "done", 4)
    recovered = replay(scheduler.events)
    assert recovered.tasks["a"].status is TaskStatus.COMPLETED
    assert recovered.results["a"] == "done"
    assert recovered.fences["a"] == 2


def test_replay_rejects_invalid_transition_and_cli_is_byte_deterministic():
    with pytest.raises(ValueError, match="unknown task"):
        replay(
            [
                json.dumps(
                    {"version": 1, "type": "lease.claimed", "at": 0, "data": {"task_id": "missing"}}
                )
            ]
        )
    scenario = [
        {"action": "submit", "task_id": "task", "payload": {"value": 9}},
        {"action": "claim", "worker_id": "first"},
        {"action": "advance", "seconds": 5},
        {"action": "claim", "worker_id": "second"},
        {
            "action": "complete",
            "task_id": "task",
            "worker_id": "first",
            "fence": 1,
            "result": "stale",
        },
        {
            "action": "complete",
            "task_id": "task",
            "worker_id": "second",
            "fence": 2,
            "result": "ok",
        },
    ]
    output = render_jsonl(scenario, seed=2026)
    assert output == render_jsonl(scenario, seed=2026)
    rows = [json.loads(line) for line in output.splitlines()]
    assert next(row for row in rows if row["type"] == "recovery")["valid"]
    assert (
        next(
            row for row in rows if row.get("worker_id") == "first" and row["type"] == "completion"
        )["accepted"]
        is False
    )
    assert next(row for row in rows if row["type"] == "tasks")["tasks"] == {"task": "completed"}
