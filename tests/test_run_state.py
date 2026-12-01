"""Behavioral checks for incremental run-state projection."""

import json

import pytest

from omniagent.run_state import Event, Projection


def event(kind, event_id, timestamp, **payload):
    return Event("r1", kind, timestamp, event_id, payload)


def test_equal_time_order_and_snapshot_round_trip():
    projection = Projection()
    records = [event("run.started", "1", 1), event("task.started", "2", 1, task_id="t"),
               event("artifact.created", "3", 1, task_id="t", artifact_id="a"),
               event("task.completed", "4", 2, task_id="t"),
               event("run.completed", "5", 3)]
    assert all(projection.apply(record) for record in records)
    restored = Projection.from_snapshot(json.loads(json.dumps(projection.snapshot())))
    assert restored.state.to_dict() == projection.state.to_dict()
    assert restored.snapshot() == projection.snapshot()
    assert restored.state.tasks["t"].artifacts[0]["artifact_id"] == "a"


def test_diagnostics_for_unknown_duplicate_and_invalid_transition():
    projection = Projection()
    start = event("run.started", "1", 1)
    assert projection.apply(start)
    assert not projection.apply(start)
    assert not projection.apply(event("future.kind", "2", 2))
    assert not projection.apply(event("run.started", "3", 2))
    assert [item["code"] for item in projection.diagnostics] == [
        "DUPLICATE_EVENT", "UNKNOWN_EVENT_KIND", "INVALID_TRANSITION"
    ]


def test_snapshot_integrity_is_checked():
    projection = Projection()
    projection.apply(event("run.started", "1", 1))
    snapshot = projection.snapshot()
    snapshot["state"]["status"] = "failed"
    with pytest.raises(ValueError, match="integrity"):
        Projection.from_snapshot(snapshot)


def test_budget_exhaustion_is_a_terminal_attributed_lifecycle_outcome():
    projection = Projection()
    assert projection.apply(event("run.started", "1", 1))
    assert projection.apply(event("run.budget_exhausted", "2", 2,
                                  owner="agent-a", limit="model_tokens", requested=12,
                                  remaining=4))
    assert projection.state.status == "cancelled"
    assert projection.state.outcome == {
        "kind": "run.budget_exhausted", "owner": "agent-a", "limit": "model_tokens",
        "requested": 12, "remaining": 4,
    }
