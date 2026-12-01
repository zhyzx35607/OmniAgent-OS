import json

import pytest

from omniagent.fair_scheduler import (
    AdmissionConfig,
    FairAdmissionScheduler,
    TenantPolicy,
    replay_lines,
)


def test_weighted_service_aging_and_replay_are_deterministic():
    lines = [
        json.dumps({"type": "arrival", "run_id": "a0", "tenant": "a", "time": 0}),
        json.dumps({"type": "arrival", "run_id": "b0", "tenant": "b", "time": 0}),
        json.dumps({"type": "arrival", "run_id": "a1", "tenant": "a", "time": 0}),
        json.dumps({"type": "arrival", "run_id": "b1", "tenant": "b", "time": 0}),
        json.dumps({"type": "completion", "run_id": "a0", "time": 2}),
        json.dumps({"type": "completion", "run_id": "b0", "time": 3}),
        json.dumps({"type": "completion", "run_id": "a1", "time": 4}),
        json.dumps({"type": "completion", "run_id": "b1", "time": 5}),
    ]
    config = AdmissionConfig(1, {"a": TenantPolicy(2, 1), "b": TenantPolicy(1, 1)},
                             aging_interval=1, aging_boost=1)
    first = replay_lines(lines, config)
    assert first == replay_lines(lines, config)
    shares = first["metrics"]["per_tenant"]
    assert shares["a"]["admitted"] >= 1
    assert shares["b"]["admitted"] >= 1
    assert first["metrics"]["peak_concurrency"] == 1
    admitted = [d["run_id"] for d in first["decisions"] if d["type"] == "admission"]
    assert len(admitted) == len(set(admitted))


def test_global_and_tenant_limits_and_cancel_release():
    scheduler = FairAdmissionScheduler(AdmissionConfig(2, {"t": TenantPolicy(1, 1)}))
    scheduler.submit("one", "t", 0)
    scheduler.submit("two", "t", 0)
    scheduler.submit("other", "u", 0)
    assert len(scheduler.running) == 2
    assert "two" in scheduler.waiting
    decisions = scheduler.cancel("one", 1)
    assert "two" in scheduler.running
    assert any(d["type"] == "admission" and d["run_id"] == "two" for d in decisions)
    assert len(scheduler.running) <= scheduler.config.capacity
    assert len([r for r in scheduler.running.values() if r["tenant"] == "t"]) == 1


def test_waiting_age_breaks_weight_advantage_and_input_is_bounded():
    scheduler = FairAdmissionScheduler(AdmissionConfig(1, {"fast": TenantPolicy(10, 1),
                                                          "old": TenantPolicy(1, 1)},
                                                        aging_interval=1, aging_boost=2))
    scheduler.submit("busy", "fast", 0)
    scheduler.submit("old", "old", 0)
    # A fresh high-weight arrival at the release boundary cannot overtake the
    # already-aged request, even though its tenant has the larger weight.
    scheduler.submit("fresh", "fast", 1)
    scheduler.complete("busy", 1)
    assert "old" in scheduler.running
    with pytest.raises(ValueError, match="event limit"):
        replay_lines(["{}", "{}"], AdmissionConfig(1, max_events=1))
