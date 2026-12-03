"""Deterministic partition and worker recovery scenario."""

from __future__ import annotations

import json
import sys

from .core import InMemoryPersistence, LeaseCoordinator, LeaseError, StaleFence


class TickClock:
    def __init__(self) -> None:
        self.tick = 10

    def now(self) -> int:
        return self.tick


def run_scenario() -> dict[str, object]:
    store = InMemoryPersistence()
    clock = TickClock()
    coordinator = LeaseCoordinator(clock, store)
    first = coordinator.acquire("worker-a", 5)
    coordinator.commit("worker-a", first.token, "job-7", "partial")
    # Worker A becomes partitioned until its lease expires.
    clock.tick = first.expires_at
    coordinator.expire()
    clock.tick += 1
    second = coordinator.acquire("worker-b", 5)
    coordinator.commit("worker-b", second.token, "job-7", "recovered")
    try:
        coordinator.commit("worker-a", first.token, "job-7", "stale")
        worker_commit_rejected = False
    except LeaseError:
        worker_commit_rejected = True
    try:
        store.commit("job-7", first.token, "stale")
        persistence_commit_rejected = False
    except StaleFence:
        persistence_commit_rejected = True
    replay = LeaseCoordinator.replay(TickClock(), coordinator.events)
    return {
        "scenario": "partition_recovery",
        "history": coordinator.history(),
        "rejected_stale_writes": int(worker_commit_rejected)
        + int(persistence_commit_rejected),
        "recovery": {
            "stored_value": store.values["job-7"][1],
            "stale_worker_commit_rejected": worker_commit_rejected,
            "stale_token_rejected": persistence_commit_rejected,
            "recovered_token": second.token,
            "replayed_value": replay.persistence.values["job-7"][1],
            "replayed_history_matches": replay.history() == coordinator.history(),
        },
    }


def main(argv: list[str] | None = None) -> int:
    del argv
    print(json.dumps(run_scenario(), sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
