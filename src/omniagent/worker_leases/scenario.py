"""Deterministic fault scenario for exercising lease fencing and recovery."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from .core import Scheduler
from .store import EventLog


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def run_scenario(seed: int = 7) -> list[dict[str, Any]]:
    """Run pauses, duplicate delivery, stale commit, and recovery with logical time.

    The seed is included in every output stream as scenario metadata. Scheduling
    itself is deliberately fixed so a given seed always yields byte-identical JSONL.
    """
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")
    clock = _Clock()
    output: list[dict[str, Any]] = [{"version": 1, "type": "scenario", "seed": seed}]
    with tempfile.TemporaryDirectory(prefix="omniagent-lease-") as directory:
        path = Path(directory) / "events.jsonl"
        log = EventLog(path)
        scheduler = Scheduler(log, lease_seconds=5.0, clock=clock)
        scheduler.submit("task-1", {"operation": "add", "value": 4, "add": 3})

        first = scheduler.poll("worker-a")
        if first is None:
            raise RuntimeError("initial claim unexpectedly failed")
        output.append(
            _transition("claimed", first.task_id, first.worker_id, first.fence, first.expires_at)
        )

        # A duplicate delivery while a lease is live must not create a second owner.
        duplicate = scheduler.poll("worker-duplicate")
        output.append(
            {"type": "duplicate_claim", "accepted": duplicate is not None, "owner": first.worker_id}
        )

        # Worker A pauses beyond expiry. Worker B recovers the task with a higher fence.
        clock.now = first.expires_at
        renewal_won_race = scheduler.renew(first.task_id, first.worker_id, first.fence)
        output.append(
            {
                "type": "renewal_race",
                "worker_id": first.worker_id,
                "fence": first.fence,
                "accepted": renewal_won_race is not None,
                "rejected": renewal_won_race is None,
                "at": clock.now,
            }
        )
        output.append(
            {
                "type": "lease_transition",
                "transition": "expired",
                "task_id": first.task_id,
                "worker_id": first.worker_id,
                "fence": first.fence,
                "at": clock.now,
            }
        )
        recovered_log = EventLog(path)
        recovered = Scheduler(recovered_log, lease_seconds=5.0, clock=clock)
        output.append({"type": "recovery", **recovered.reconcile()})
        second = recovered.poll("worker-b")
        if second is None:
            raise RuntimeError("recovery claim unexpectedly failed")
        output.append(
            _transition(
                "recovered", second.task_id, second.worker_id, second.fence, second.expires_at
            )
        )

        # The paused worker returns late. Its old token must fail the conditional commit.
        clock.now = second.expires_at - 1
        stale_accepted = recovered.complete("task-1", first.worker_id, first.fence, {"value": 7})
        output.append(
            {
                "type": "stale_commit",
                "worker_id": first.worker_id,
                "fence": first.fence,
                "accepted": stale_accepted,
                "rejected": not stale_accepted,
            }
        )

        accepted = recovered.complete("task-1", second.worker_id, second.fence, {"value": 7})
        duplicate_commit = recovered.complete(
            "task-1", second.worker_id, second.fence, {"value": 7}
        )
        output.append(
            {
                "type": "commit",
                "worker_id": second.worker_id,
                "fence": second.fence,
                "accepted": accepted,
                "duplicate_idempotent": duplicate_commit,
            }
        )
        state = recovered.state
        completion = state["completions"].get("task-1")
        output.append(
            {
                "type": "final",
                "task_id": "task-1",
                "status": state["tasks"]["task-1"]["status"],
                "owner": completion["worker_id"] if completion else None,
                "fence": completion["fence"] if completion else None,
                "result": completion["result"] if completion else None,
            }
        )
    return output


def _transition(
    kind: str, task_id: str, worker_id: str, fence: int, expires_at: float
) -> dict[str, Any]:
    return {
        "type": "lease_transition",
        "transition": kind,
        "task_id": task_id,
        "worker_id": worker_id,
        "fence": fence,
        "expires_at": expires_at,
    }


def render_jsonl(seed: int = 7) -> str:
    """Return canonical JSONL suitable for replay comparisons and CLI output."""
    return "".join(
        json.dumps(
            {"version": 1, **record}, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        + "\n"
        for record in run_scenario(seed)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    print(render_jsonl(args.seed), end="")


if __name__ == "__main__":
    main()
