from concurrent.futures import ThreadPoolExecutor

import pytest

from omniagent.lease_scheduler import InMemoryLeaseStore, LeaseLost, LeaseScheduler
from omniagent.lease_scheduler.scenario import render_jsonl


class Clock:
    now = 10.0

    def __call__(self):
        return self.now


def test_expiry_restart_and_fenced_completion():
    clock = Clock()
    store = InMemoryLeaseStore()
    scheduler = LeaseScheduler(store, lease_seconds=4, max_lease_seconds=8, clock=clock)
    scheduler.submit("task", {"value": 5})
    first = scheduler.claim("worker-a")
    assert first is not None and first.fencing_token == 1
    renewed = scheduler.renew(first)
    clock.now = renewed.expires_at
    recovered = LeaseScheduler(store, lease_seconds=4, max_lease_seconds=8, clock=clock)
    second = recovered.claim("worker-b")
    assert second is not None and second.fencing_token == 2
    with pytest.raises(LeaseLost):
        recovered.complete(renewed, "stale")
    completion = recovered.complete(second, "result")
    assert completion.result == "result"
    assert recovered.state("task")[0] == "completed"


def test_atomic_claim_and_deterministic_fault_scenario():
    scheduler = LeaseScheduler(InMemoryLeaseStore())
    scheduler.submit("task", {})
    with ThreadPoolExecutor(max_workers=8) as pool:
        leases = list(pool.map(lambda index: scheduler.claim(f"worker-{index}"), range(8)))
    assert sum(lease is not None for lease in leases) == 1
    rendered = render_jsonl(42)
    assert rendered == render_jsonl(42)
    assert '"rejected":true' in rendered
