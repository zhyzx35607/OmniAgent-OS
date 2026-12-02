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


def test_capability_budget_queue_bound_and_weighted_service():
    config = AdmissionConfig(1, {
        "capable": TenantPolicy(2, 1, frozenset({"gpu"})),
        "plain": TenantPolicy(1, 1),
    }, max_queue=1)
    scheduler = FairAdmissionScheduler(config)
    scheduler.submit("gpu-run", "capable", 0, cost=2, capabilities={"gpu"}, budget=2)
    scheduler.submit("waiting", "plain", 0)
    rejected = scheduler.submit("overflow", "plain", 0)
    assert rejected[0]["reason"] == "queue_full"
    assert "gpu-run" in scheduler.running
    scheduler.complete("gpu-run", 2)
    assert "waiting" in scheduler.running
    assert scheduler.result()["metrics"]["per_tenant"]["plain"]["rejected"] == 1


def test_seeded_workload_report_is_byte_stable():
    from omniagent.fair_scheduler import canonical_json, compare_workload, seeded_workload

    workload = seeded_workload(71, 20)
    assert canonical_json(compare_workload(workload)) == canonical_json(compare_workload(workload))


def test_long_backlog_tracks_weighted_allocation_share():
    from omniagent.fair_scheduler import compare_workload, seeded_workload

    report = compare_workload(seeded_workload(9, 300), capacity=1)["reports"]["weighted"]
    shares = report["metrics"]["per_tenant"]
    total_weight = 3.5
    for tenant, weight in (("alpha", 2.0), ("beta", 1.0), ("gamma", 0.5)):
        target = weight / total_weight
        assert abs(shares[tenant]["service_share"] - target) < 0.06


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
