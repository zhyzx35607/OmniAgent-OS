"""Deterministic lease fault injection runner."""

from __future__ import annotations

import json
from typing import Any

from .core import LeaseLost, LeaseScheduler
from .store import InMemoryLeaseStore


class _Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


def run_scenario(seed: int = 7) -> list[dict[str, Any]]:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")
    clock = _Clock()
    store = InMemoryLeaseStore()
    scheduler = LeaseScheduler(store, lease_seconds=5, max_lease_seconds=10, clock=clock)
    scheduler.submit("task-1", {"value": 7})
    first = scheduler.claim("worker-a")
    assert first is not None
    renewed = scheduler.renew(first)
    clock.now = renewed.expires_at
    try:
        scheduler.renew(renewed)
    except LeaseLost:
        renewal_rejected = True
    else:
        renewal_rejected = False
    restarted = LeaseScheduler(store, lease_seconds=5, max_lease_seconds=10, clock=clock)
    second = restarted.claim("worker-b")
    assert second is not None
    try:
        restarted.complete(first, {"stale": True})
    except LeaseLost:
        stale_rejected = True
    else:
        stale_rejected = False
    committed = restarted.complete(second, {"value": 7})
    return [
        {"type": "scenario", "seed": seed},
        {"type": "renewal", "accepted": True, "expires_at": renewed.expires_at},
        {"type": "expiry_race", "rejected": renewal_rejected},
        {"type": "restart_claim", "fencing_token": second.fencing_token},
        {"type": "stale_completion", "rejected": stale_rejected},
        {
            "type": "completion",
            "fencing_token": committed.fencing_token,
            "result": committed.result,
        },
    ]


def render_jsonl(seed: int = 7) -> str:
    return "".join(
        json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
        for row in run_scenario(seed)
    )


def main() -> None:
    print(render_jsonl(), end="")


if __name__ == "__main__":
    main()
