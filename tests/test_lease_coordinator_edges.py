import pytest

from omniagent.lease_coordinator import InMemoryPersistence, LeaseCoordinator, StaleFence


class MutableClock:
    def __init__(self, tick=0):
        self.tick = tick

    def now(self):
        return self.tick


class SteppingClock:
    def __init__(self):
        self.reads = []

    def now(self):
        tick = len(self.reads) * 10
        self.reads.append(tick)
        return tick


def test_reacquiring_expired_worker_produces_replayable_history():
    clock = MutableClock()
    coordinator = LeaseCoordinator(clock)
    first = coordinator.acquire("worker", 2)
    clock.tick = first.expires_at

    second = coordinator.acquire("worker", 3)

    replay = LeaseCoordinator.replay(MutableClock(clock.tick), coordinator.events)
    assert second.token > first.token
    assert replay.history() == coordinator.history()
    assert replay.leases["worker"] == second


def test_clock_regression_is_rejected_without_mutating_state():
    clock = MutableClock(10)
    coordinator = LeaseCoordinator(clock)
    coordinator.acquire("worker-a", 5)
    old_leases = coordinator.leases.copy()
    old_events = coordinator.events.copy()
    old_next_token = coordinator.next_token
    clock.tick = 9

    with pytest.raises(ValueError):
        coordinator.acquire("worker-b", 5)

    assert coordinator.leases == old_leases
    assert coordinator.events == old_events
    assert coordinator.next_token == old_next_token


def test_commit_and_revoke_each_use_one_captured_logical_tick():
    clock = SteppingClock()
    coordinator = LeaseCoordinator(clock)
    lease = coordinator.acquire("worker", 100)

    coordinator.commit("worker", lease.token, "result", "done")
    coordinator.revoke("worker", lease.token)

    assert clock.reads == [0, 10, 20]
    assert [event.tick for event in coordinator.events] == [0, 10, 20]
    assert LeaseCoordinator.replay(MutableClock(20), coordinator.events).history() == (
        coordinator.history()
    )


def test_new_grant_advances_persistence_fence_before_any_result_is_written():
    clock = MutableClock()
    store = InMemoryPersistence()
    coordinator = LeaseCoordinator(clock, store)
    old = coordinator.acquire("worker-a", 2)
    clock.tick = old.expires_at
    coordinator.acquire("worker-b", 5)

    with pytest.raises(StaleFence):
        store.commit("unwritten-result", old.token, "stale")

    assert "unwritten-result" not in store.values


def test_old_active_lease_cannot_renew_after_a_newer_worker_is_granted():
    clock = MutableClock()
    coordinator = LeaseCoordinator(clock)
    old = coordinator.acquire("worker-a", 5)
    coordinator.acquire("worker-b", 5)

    with pytest.raises(StaleFence):
        coordinator.renew("worker-a", old.token, 5)


def test_shared_persistence_allocates_unique_tokens_across_coordinators():
    clock = MutableClock()
    store = InMemoryPersistence()
    first_coordinator = LeaseCoordinator(clock, store)
    second_coordinator = LeaseCoordinator(clock, store)

    first = first_coordinator.acquire("worker-a", 5)
    second = second_coordinator.acquire("worker-b", 5)

    assert (first.token, second.token) == (1, 2)
    with pytest.raises(StaleFence):
        first_coordinator.commit("worker-a", first.token, "result", "stale")
    second_coordinator.commit("worker-b", second.token, "result", "current")
    assert store.values["result"] == (second.token, "current")
