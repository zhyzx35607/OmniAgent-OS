"""Seeded JSONL trace export and deterministic load replay."""

from __future__ import annotations

import argparse
import asyncio
import json
import random
from pathlib import Path
from typing import Any

from .core import AgentRunEvent, ExportCursor, TraceSpanRecord, TraceStream


def _event_from_dict(value: dict[str, Any]) -> AgentRunEvent:
    return AgentRunEvent(**value)


async def _run(
    events: list[AgentRunEvent], batch_size: int, capacity: int
) -> tuple[list[dict], dict]:
    output: list[dict] = []

    async def export(batch: list[TraceSpanRecord], idempotency_key: str) -> int:
        del idempotency_key
        output.extend({**record.__dict__} for record in batch)
        await asyncio.sleep(0)
        return len(batch)

    stream = TraceStream(export, capacity=capacity, batch_size=batch_size)
    for event in events:
        await stream.emit(event)
    await stream.close()
    metrics = stream.metrics
    duration_ns = (events[-1].timestamp_ns - events[0].timestamp_ns) if events else 0
    metrics["throughput_per_second"] = (
        0.0 if duration_ns <= 0 else round(len(output) * 1_000_000_000 / duration_ns, 6)
    )
    metrics["elapsed_seconds"] = 0.0
    return output, metrics


async def _load(seed: int, count: int, batch_size: int, capacity: int) -> dict[str, Any]:
    randomizer = random.Random(seed)
    events = [
        AgentRunEvent(
            run_id=f"seed-{seed}",
            sequence=index,
            timestamp_ns=index * 1_000_000,
            kind="agent.step",
            agent_id=f"agent-{randomizer.randrange(4)}",
            parent_id=None if index == 0 else f"parent-{index // 8}",
            causal_id=f"cause-{index // 3}",
            attributes={"work": randomizer.randrange(1, 100)},
        )
        for index in range(count)
    ]
    first, metrics = await _run(events, batch_size, capacity)
    second, replay_metrics = await _run(events, batch_size, capacity)
    return {
        "seed": seed,
        "event_count": count,
        "ordering_identical": first == second,
        "cursor_progression_identical": metrics["cursor"] == replay_metrics["cursor"],
        "metrics_identical": metrics == replay_metrics,
        "first_sequence": first[0]["sequence"] if first else None,
        "last_sequence": first[-1]["sequence"] if first else None,
        "metrics": metrics,
    }


async def _export_file(source: Path, destination: Path, batch_size: int, capacity: int) -> dict:
    rows = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line]
    events = [_event_from_dict(row) for row in rows]
    cursor_path = destination.with_suffix(destination.suffix + ".cursor")
    cursor = ExportCursor(int(cursor_path.read_text()) if cursor_path.exists() else 0)
    if cursor.offset > len(events):
        raise ValueError("cursor is ahead of source events")
    if destination.exists():
        existing = destination.read_text(encoding="utf-8").splitlines()
        if len(existing) < cursor.offset:
            raise ValueError("export output is shorter than its saved cursor")
        for index, line in enumerate(existing[: cursor.offset]):
            if json.loads(line)["sequence"] != events[index].sequence:
                raise ValueError("saved output does not match source at cursor")
    pending_events = events[cursor.offset :]
    destination.parent.mkdir(parents=True, exist_ok=True)

    async def export(batch: list[TraceSpanRecord], idempotency_key: str) -> int:
        del idempotency_key
        with destination.open("a", encoding="utf-8") as output:
            for record in batch:
                output.write(
                    json.dumps(record.__dict__, sort_keys=True, separators=(",", ":")) + "\n"
                )
        return len(batch)

    stream = TraceStream(
        export, capacity=capacity, batch_size=batch_size, cursor=cursor
    )
    if events and cursor.offset:
        stream._last_sequence[events[0].run_id] = events[cursor.offset - 1].sequence
    for event in pending_events:
        await stream.emit(event)
    await stream.close()
    cursor_path.write_text(str(cursor.offset), encoding="ascii")
    return stream.metrics


def main() -> None:
    parser = argparse.ArgumentParser(description="Export agent-run events as causal trace JSONL")
    subparsers = parser.add_subparsers(dest="command", required=True)
    export_parser = subparsers.add_parser("export")
    export_parser.add_argument("source", type=Path)
    export_parser.add_argument("destination", type=Path)
    export_parser.add_argument("--batch-size", type=int, default=64)
    export_parser.add_argument("--capacity", type=int, default=1024)
    load_parser = subparsers.add_parser("load")
    load_parser.add_argument("--seed", type=int, default=7)
    load_parser.add_argument("--count", type=int, default=10000)
    load_parser.add_argument("--batch-size", type=int, default=64)
    load_parser.add_argument("--capacity", type=int, default=1024)
    args = parser.parse_args()
    if args.command == "export":
        report = asyncio.run(
            _export_file(args.source, args.destination, args.batch_size, args.capacity)
        )
    else:
        report = asyncio.run(_load(args.seed, args.count, args.batch_size, args.capacity))
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
