"""Seeded synthetic benchmark for bounded causal trace ingestion."""

from __future__ import annotations

import argparse
import json
import random
import time

from omniagent.tracing import InMemoryTraceSink, TraceLedger


def run(seed: int, agents: int, events: int, limit: int) -> dict[str, int | float]:
    rng = random.Random(seed)
    sink = InMemoryTraceSink(
        max_events=limit, max_bytes=max(4096, limit * 512), overflow="drop_newest"
    )
    start = time.perf_counter()
    for agent_index in range(agents):
        ledger = TraceLedger(f"run-{agent_index}", sink)
        root_id = f"agent-{agent_index}"
        ledger.add_span(
            span_id=root_id, name="agent.run", kind="agent", start_ns=agent_index * events
        )
        for event_index in range(events):
            stamp = agent_index * (events + 1) + event_index + 1
            ledger.add_span(
                span_id=f"tool-{agent_index}-{event_index}",
                name="tool.call",
                kind="tool",
                start_ns=stamp,
                end_ns=stamp + rng.randrange(1, 1000),
                parent_span_id=root_id,
                attributes={"agent": f"agent-{agent_index}", "index": event_index},
            )
    elapsed = time.perf_counter() - start
    return {
        "seed": seed,
        "attempted_events": agents * (events + 1),
        "stored_events": len(sink.records()),
        "dropped_events": sink.dropped,
        "configured_limit": limit,
        "elapsed_seconds": elapsed,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=4821)
    parser.add_argument("--agents", type=int, default=8)
    parser.add_argument("--events", type=int, default=1000)
    parser.add_argument("--limit", type=int, default=4096)
    args = parser.parse_args()
    report = run(args.seed, args.agents, args.events, args.limit)
    print(json.dumps(report, sort_keys=True))
    if report["stored_events"] > report["configured_limit"]:
        raise SystemExit("sink exceeded configured event limit")


if __name__ == "__main__":
    main()
