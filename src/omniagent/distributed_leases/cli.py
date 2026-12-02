"""Run a bounded JSONL lease scenario and report its replayed outcome."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from .core import Scheduler

MAX_INPUT_BYTES = 1_000_000
MAX_LINES = 2_000


def run_scenario(records: list[dict[str, Any]], seed: int = 0) -> list[dict[str, Any]]:
    scheduler = Scheduler(lease_seconds=5)
    now = 0.0
    for record in records:
        action = record.get("action")
        if action == "submit":
            scheduler.submit(record["task_id"], record.get("payload", {}), now)
        elif action == "claim":
            lease = scheduler.claim(record["worker_id"], now)
            if lease is None:
                scheduler.snapshot.history.append(
                    {"type": "conflict", "worker_id": record["worker_id"]}
                )
            else:
                scheduler.snapshot.history.append(
                    {
                        "type": "claim",
                        "task_id": lease.task_id,
                        "worker_id": lease.worker_id,
                        "fence": lease.token.value,
                    }
                )
        elif action == "advance":
            delta = record["seconds"]
            if (
                isinstance(delta, bool)
                or not isinstance(delta, (int, float))
                or not math.isfinite(delta)
                or delta < 0
            ):
                raise ValueError("advance seconds must be a non-negative number")
            now += delta
            scheduler._expire_due(now)
        elif action == "renew":
            lease = scheduler.renew(record["task_id"], record["worker_id"], record["fence"], now)
            scheduler.snapshot.history.append(
                {"type": "renewal", "task_id": record["task_id"], "accepted": lease is not None}
            )
        elif action == "complete":
            accepted = scheduler.complete(
                record["task_id"], record["worker_id"], record["fence"], record.get("result"), now
            )
            scheduler.snapshot.history.append(
                {
                    "type": "completion",
                    "task_id": record["task_id"],
                    "worker_id": record["worker_id"],
                    "fence": record["fence"],
                    "accepted": accepted,
                }
            )
        else:
            raise ValueError(f"unknown action {action!r}")
    recovered = scheduler.recover()
    return [
        {"type": "scenario", "version": 1, "seed": seed},
        *[{"type": "event", **event} for event in scheduler.event_rows()],
        {"type": "recovery", "valid": recovered.tasks == scheduler.snapshot.tasks},
        {
            "type": "tasks",
            "tasks": {key: task.status.value for key, task in sorted(recovered.tasks.items())},
        },
        {
            "type": "utilization",
            "workers": {key: worker.claims for key, worker in sorted(recovered.workers.items())},
        },
        *[
            row
            for row in scheduler.snapshot.history
            if row.get("type") in {"conflict", "completion", "renewal"}
        ],
    ]


def render_jsonl(records: list[dict[str, Any]], seed: int = 0) -> str:
    return "".join(
        json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
        for row in run_scenario(records, seed)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("input", nargs="?", default="-")
    args = parser.parse_args()
    if args.input == "-":
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    else:
        raw = Path(args.input).read_bytes()[: MAX_INPUT_BYTES + 1]
    if len(raw) > MAX_INPUT_BYTES:
        parser.error("input exceeds 1 MB")
    try:
        lines = raw.splitlines()
        if len(lines) > MAX_LINES:
            raise ValueError("input exceeds 2000 JSONL rows")
        rows = [json.loads(line) for line in lines if line.strip()]
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError("each JSONL row must be an object")
        print(render_jsonl(rows, args.seed), end="")
    except (ValueError, KeyError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
