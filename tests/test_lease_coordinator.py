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


def test_scenario_json_is_deterministic_and_rejects_stale_commit():
    first = json.dumps(run_scenario(), sort_keys=True, separators=(",", ":"))
    second = json.dumps(run_scenario(), sort_keys=True, separators=(",", ":"))
    assert first.encode() == second.encode()
    assert json.loads(first)["recovery"]["stale_token_rejected"] is True
