import json

import pytest

from omniagent.lease_coordinator import InMemoryPersistence, LeaseCoordinator, StaleFence
from omniagent.lease_coordinator.scenario import run_scenario


class Clock:
    def __init__(self):
        self.tick = 0

    def now(self):
        return self.tick


def test_lease_transitions_fence_writes_and_replay_history():
    clock = Clock()
    store = InMemoryPersistence()
    coordinator = LeaseCoordinator(clock, store)
    old = coordinator.acquire("worker", 2)
    coordinator.commit("worker", old.token, "result", "first")
    renewed = coordinator.renew("worker", old.token, 3)
    with pytest.raises(StaleFence):
        coordinator.commit("worker", old.token, "result", "stale")
    coordinator.commit("worker", renewed.token, "result", "second")
    clock.tick = 3
    assert len(coordinator.expire()) == 1
    replay = LeaseCoordinator.replay(clock, coordinator.events)
    assert replay.history() == coordinator.history()
    assert replay.leases["worker"].active is False
    assert replay.persistence.values["result"] == (renewed.token, "second")


def test_replay_rejects_non_monotonic_tokens_and_failure_keeps_state_unchanged():
    class FailingInjector:
        def fail(self, point):
            return point == "renew"

    clock = Clock()
    coordinator = LeaseCoordinator(clock, failures=FailingInjector())
    lease = coordinator.acquire("worker", 4)
    with pytest.raises(ValueError, match="injected_failure:renew"):
        coordinator.renew("worker", lease.token, 4)
    assert coordinator.leases["worker"] == lease
    assert len(coordinator.events) == 1

    malformed = [coordinator.events[0], coordinator.events[0]]
    malformed[1] = malformed[1].__class__(2, "acquire", "other", 1, 0, 4)
    with pytest.raises(ValueError, match="non_monotonic_fencing_token"):
        LeaseCoordinator.replay(clock, malformed)


def test_scenario_json_is_deterministic_and_rejects_stale_commit():
    first = json.dumps(run_scenario(), sort_keys=True, separators=(",", ":"))
    second = json.dumps(run_scenario(), sort_keys=True, separators=(",", ":"))
    assert first.encode() == second.encode()
    assert json.loads(first)["recovery"]["stale_token_rejected"] is True


def test_global_fence_rejects_old_worker_after_newer_worker_commits_other_key():
    clock = Clock()
    store = InMemoryPersistence()
    coordinator = LeaseCoordinator(clock, store)
    old = coordinator.acquire("old-worker", 2)
    clock.tick = 2
    coordinator.expire()
    current = coordinator.acquire("current-worker", 5)
    coordinator.commit("current-worker", current.token, "current", "accepted")

    with pytest.raises(StaleFence):
        store.commit("obsolete", old.token, "rejected")

    assert "obsolete" not in store.values
