"""Versioned JSONL scenario for lease contention, expiry, and recovery."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from .coordinator import LeaseCoordinator
from .store import SQLiteLeaseStore


class _Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


def scenario(seed: int = 7) -> list[dict[str, Any]]:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")
    clock = _Clock()
    rows: list[dict[str, Any]] = [{"type": "scenario", "seed": seed}]
    with tempfile.TemporaryDirectory(prefix="task-leases-") as directory:
        coordinator = LeaseCoordinator(
            SQLiteLeaseStore(Path(directory) / "leases.sqlite"), lease_seconds=5, clock=clock
        )
        coordinator.submit("task-1", {"operation": "sum", "values": [2, 5]})
        first = coordinator.acquire("worker-a", "request-a")
        if first is None:
            raise RuntimeError("initial acquisition failed")
        rows.append(_lease_row("acquired", first))
        blocked = coordinator.acquire("worker-b", "request-b")
        rows.append(
            {"type": "contention", "worker_id": "worker-b", "acquired": blocked is not None}
        )
        clock.now = first.expires_at
        rows.append(
            {
                "type": "expired",
                "task_id": first.task_id,
                "fence": first.fence,
                "at": clock.now,
            }
        )
        recovered = coordinator.acquire("worker-b", "request-c")
        if recovered is None:
            raise RuntimeError("expired task was not recovered")
        rows.append(_lease_row("recovered", recovered))
        stale = coordinator.commit(first.task_id, first.worker_id, first.fence, {"value": 7})
        rows.append({"type": "stale_commit", "fence": first.fence, "accepted": stale})
        committed = coordinator.commit(
            recovered.task_id, recovered.worker_id, recovered.fence, {"value": 7}
        )
        rows.append({"type": "commit", "fence": recovered.fence, "accepted": committed})
    return rows


def _lease_row(kind: str, lease) -> dict[str, Any]:
    return {
        "type": "lease",
        "transition": kind,
        "task_id": lease.task_id,
        "worker_id": lease.worker_id,
        "fence": lease.fence,
        "expires_at": lease.expires_at,
    }


def render_jsonl(seed: int = 7) -> str:
    return "".join(
        json.dumps({"version": 1, **row}, sort_keys=True, separators=(",", ":"), allow_nan=False)
        + "\n"
        for row in scenario(seed)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=7)
    arguments = parser.parse_args()
    print(render_jsonl(arguments.seed), end="")


if __name__ == "__main__":
    main()
