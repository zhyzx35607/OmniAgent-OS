"""Behavioral checks for deterministic, explainable worker admission."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omniagent.worker_admission.controller import AdmissionController
from omniagent.worker_admission.models import (
    AdmissionPolicy,
    ResourceDelta,
    ResourceVector,
    TaskRequest,
    WorkerCapacity,
    WorkerState,
)
from omniagent.worker_admission.scenario import run_jsonl


def resources(cpu: int = 1, memory: int = 1, gpu: int = 0) -> ResourceVector:
    return ResourceVector(cpu_millis=cpu, memory_mb=memory, gpu_slots=gpu)


def worker(
    worker_id: str = "w1",
    *,
    capacity: ResourceVector | None = None,
    available: ResourceVector | None = None,
    capabilities: frozenset[str] = frozenset(),
    queue_depth: int = 0,
    queue_limit: int = 8,
    state: WorkerState = WorkerState.ACTIVE,
    observed_at: int = 10,
    lease_expires_at: int | None = 100,
) -> WorkerCapacity:
    total = capacity or resources(4, 8, 1)
    return WorkerCapacity(
        worker_id=worker_id,
        total=total,
        available=available or total,
        capabilities=capabilities,
        queue_depth=queue_depth,
        queue_limit=queue_limit,
        state=state,
        observed_at=observed_at,
        lease_expires_at=lease_expires_at,
    )


def task(
    task_id: str,
    *,
    tenant: str = "team-a",
    need: ResourceVector | None = None,
    capabilities: frozenset[str] = frozenset(),
    priority: int = 0,
    enqueued_at: int = 10,
) -> TaskRequest:
    return TaskRequest(
        task_id=task_id,
        tenant_id=tenant,
        resources=need or resources(),
        capabilities=capabilities,
        priority=priority,
        enqueued_at=enqueued_at,
    )


def reason(decision: object) -> str:
    return str(decision.reason.value).lower()


def test_identical_traces_produce_byte_stable_decisions() -> None:
    workers = [worker("w-b"), worker("w-a", capacity=resources(2, 4, 0))]
    tasks = [
        task("t-2", tenant="beta", priority=1),
        task("t-1", tenant="alpha", need=resources(2, 3)),
        task("t-3", tenant="beta", need=resources(3, 1)),
    ]
    policy = AdmissionPolicy(policy_id="test-replay-v1", fairness="tenant_round_robin")

    def replay() -> str:
        decisions = AdmissionController(workers, policy).admit(tasks, now=12)
        return "\n".join(
            json.dumps(item.to_dict(), sort_keys=True, separators=(",", ":"))
            for item in decisions
        )

    assert replay() == replay()


def test_admission_consumes_all_resources_atomically() -> None:
    only_worker = worker(capacity=resources(2, 4, 0))
    controller = AdmissionController([only_worker])

    decisions = controller.admit(
        [
            task("first", need=resources(2, 3)),
            task("second", need=resources(1, 1)),
        ],
        now=11,
    )

    assert [item.status.value for item in decisions] == ["admitted", "deferred"]
    assert decisions[0].worker_id == "w1"
    assert decisions[0].capacity_delta == ResourceDelta(-2, -3, 0)
    assert controller.remaining_capacity("w1") == resources(0, 1, 0)
    assert reason(decisions[1]) == "resource_budget"


def test_completion_releases_reserved_resources_exactly_once() -> None:
    only_worker = worker(capacity=resources(2, 4, 0))
    controller = AdmissionController([only_worker])
    decision = controller.admit([task("short-lived", need=resources(2, 3))], now=11)[0]
    assert decision.status.value == "admitted"
    assert controller.remaining_capacity("w1") == resources(0, 1, 0)
    assert controller.complete("short-lived")
    assert not controller.complete("short-lived")
    assert controller.remaining_capacity("w1") == only_worker.available


def test_declared_capability_mismatch_is_rejected_with_a_reason() -> None:
    decision = AdmissionController([worker(capabilities=frozenset({"python"}))]).admit(
        [task("needs-gpu-runtime", capabilities=frozenset({"cuda"}))], now=11
    )[0]

    assert decision.status.value == "rejected"
    assert decision.worker_id is None
    assert reason(decision) == "no_compatible_worker"


def test_lost_or_stale_workers_defer_instead_of_consuming_capacity() -> None:
    cases = [
        (worker(state=WorkerState.LOST), 11, "worker_unavailable"),
        (worker(observed_at=1), 11, "stale_capacity"),
        (worker(lease_expires_at=10), 11, "lease_expired"),
    ]
    policy = AdmissionPolicy(capacity_ttl=5)

    for unavailable, now, expected_cause in cases:
        controller = AdmissionController([unavailable], policy)
        decision = controller.admit([task("pending")], now=now)[0]
        assert decision.status.value == "deferred"
        assert decision.worker_id is None
        assert reason(decision) == expected_cause
        assert controller.remaining_capacity("w1") == unavailable.available


def test_full_worker_queue_defers_without_exceeding_the_queue_limit() -> None:
    only_worker = worker(queue_depth=1, queue_limit=1)
    controller = AdmissionController([only_worker])

    decision = controller.admit([task("backpressured")], now=11)[0]

    assert decision.status.value == "deferred"
    assert "queue" in reason(decision)
    assert controller.remaining_capacity("w1") == only_worker.available


def test_pending_bound_applies_after_scheduling_and_caps_deferred_work() -> None:
    immediate = AdmissionController(
        [worker()], AdmissionPolicy(max_pending=0)
    ).admit([task("runnable")], now=11)
    assert immediate[0].status.value == "admitted"

    bounded = AdmissionController([], AdmissionPolicy(max_pending=1))
    decisions = bounded.admit([task("one"), task("two")], now=11)
    assert len(bounded.pending_task_ids()) == 1
    assert sum(item.status.value == "deferred" for item in decisions) == 1
    overflow = next(item for item in decisions if item.status.value == "rejected")
    assert reason(overflow) == "queue_full"


def test_priority_and_tenant_fairness_are_independently_configurable() -> None:
    available = [worker(capacity=resources(3, 3, 0))]
    requests = [
        task("a1", tenant="alpha", priority=0),
        task("a2", tenant="alpha", priority=0),
        task("b1", tenant="beta", priority=0),
    ]

    fifo = AdmissionController(
        available, AdmissionPolicy(fairness="fifo", priority_mode="fifo")
    ).admit(requests, now=11)
    fair = AdmissionController(
        available,
        AdmissionPolicy(fairness="tenant_round_robin", priority_mode="fifo"),
    ).admit(requests, now=11)

    assert [item.task_id for item in fifo] == ["a1", "a2", "b1"]
    assert [item.task_id for item in fair] == ["a1", "b1", "a2"]

    priority = AdmissionController(
        [worker(capacity=resources(1, 1, 0))],
        AdmissionPolicy(fairness="fifo", priority_mode="priority_first"),
    ).admit(
        [task("older", priority=0, enqueued_at=10), task("urgent", priority=9, enqueued_at=11)],
        now=12,
    )
    assert priority[0].task_id == "urgent"
    assert priority[0].status.value == "admitted"
    assert priority[1].status.value == "deferred"


def test_models_reject_negative_or_boolean_resource_counts() -> None:
    with pytest.raises(ValueError):
        resources(-1, 0, 0)
    with pytest.raises(ValueError):
        resources(True, 0, 0)  # type: ignore[arg-type]


def test_jsonl_fixtures_replay_with_capacity_and_queue_invariants() -> None:
    fixture_dir = Path(__file__).parents[1] / "src/omniagent/worker_admission/fixtures"
    summaries: dict[str, dict[str, object]] = {}
    decisions: list[dict[str, object]] = []
    for fixture in sorted(fixture_dir.glob("*.jsonl")):
        rows = [
            json.loads(line)
            for line in run_jsonl(fixture.read_text(encoding="utf-8")).splitlines()
        ]
        decisions.extend(row for row in rows if row["type"] == "decision")
        summaries.update({row["scenario_id"]: row for row in rows if row["type"] == "summary"})

    assert len(summaries) == 5
    assert all(all(summary["invariants"].values()) for summary in summaries.values())
    assert any(
        row["scenario_id"] == "contention"
        and row["status"] == "rejected"
        and row["reason"]
        for row in decisions
    )
    assert any(
        row["scenario_id"] == "worker-loss"
        and row["status"] == "deferred"
        and row["reason"] == "worker_unavailable"
        for row in decisions
    )
