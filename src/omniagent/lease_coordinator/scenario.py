"""Deterministic partition and worker recovery scenario."""

from __future__ import annotations

import json
import sys

from .core import InMemoryPersistence, LeaseCoordinator, StaleFence


class TickClock:
    def now(self) -> int:
        return 10


def run_scenario() -> dict[str, object]:
    store = InMemoryPersistence()
    coordinator = LeaseCoordinator(TickClock(), store)
    first = coordinator.acquire("worker-a", 5)
    coordinator.commit("worker-a", first.token, "job-7", "partial")
    coordinator.expire()
    second = coordinator.acquire("worker-b", 5)
    coordinator.commit("worker-b", second.token, "job-7", "recovered")
    try:
        coordinator.commit("worker-a", first.token, "job-7", "stale")
        rejected = False
    except (StaleFence, ValueError):
        rejected = True
    return {
        "scenario": "partition_recovery",
        "history": coordinator.history(),
        "rejected_stale_writes": int(rejected),
        "recovery": {"stored_value": store.values["job-7"][1], "stale_token_rejected": rejected},
    }


def main(argv: list[str] | None = None) -> int:
    del argv
    print(json.dumps(run_scenario(), sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
