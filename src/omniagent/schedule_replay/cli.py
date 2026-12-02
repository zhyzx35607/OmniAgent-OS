"""JSONL CLI for deterministic schedule replay."""

from __future__ import annotations

import argparse
import json
import random
import sys

from .core import EventStreamConfig, canonical_json, replay_lines


def _synthetic(seed: int, count: int) -> list[str]:
    if count <= 0:
        raise ValueError("task count must be positive")
    rng = random.Random(seed)
    records = [
        {"version": 1, "sequence": 0, "type": "resource", "resource": "worker", "capacity": 2}
    ]
    for index in range(count):
        dependencies = [] if index < 2 or rng.randrange(2) else [f"task-{index - 1:04d}"]
        records.append(
            {
                "version": 1,
                "sequence": len(records),
                "type": "task",
                "task_id": f"task-{index:04d}",
                "resources": {"worker": 1},
                "dependencies": dependencies,
            }
        )
    records.extend(
        {"version": 1, "sequence": len(records), "type": "complete", "task_id": task}
        for task in (f"task-{index:04d}" for index in range(min(2, count)))
    )
    return [json.dumps(record, sort_keys=True, separators=(",", ":")) for record in records]


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-schedule-replay")
    parser.add_argument("--input", default="-", help="JSONL input, or stdin")
    parser.add_argument("--seed", type=int, help="generate synthetic workload")
    parser.add_argument("--tasks", type=int, default=8)
    parser.add_argument("--max-events", type=int, default=100_000)
    parser.add_argument("--max-line-bytes", type=int, default=1_048_576)
    args = parser.parse_args()
    try:
        if args.seed is not None:
            lines = _synthetic(args.seed, args.tasks)
        elif args.input == "-":
            lines = sys.stdin.read().splitlines()
        else:
            with open(args.input, encoding="utf-8") as source:
                lines = source.read().splitlines()
        result = replay_lines(lines, EventStreamConfig(args.max_events, args.max_line_bytes))
        print(canonical_json({"outcome": "ok", **result.as_dict()}), end="")
    except (ValueError, OSError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
