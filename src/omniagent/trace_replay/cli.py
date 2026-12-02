"""Command line replay and divergence reporting for JSONL traces."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .engine import compare_events
from .model import TraceEvent, load_jsonl


def replay_report(events: list[TraceEvent], *, context: int = 2) -> dict[str, Any]:
    """Compare each recorded decision with its optional expected_decision.

    Event payloads without an expected_decision are treated as their own baseline,
    making a plain trace replay a deterministic integrity report.
    """
    expected: list[TraceEvent] = []
    actual: list[TraceEvent] = []
    for event in events:
        if event.kind != "decision":
            continue
        if "decision" not in event.payload:
            raise ValueError(f"decision event {event.sequence} lacks payload.decision")
        actual_payload = {"decision": event.payload["decision"]}
        expected_payload = {
            "decision": event.payload.get("expected_decision", event.payload["decision"])
        }
        expected.append(
            TraceEvent(
                event.run_id,
                event.step_id,
                event.causal_id,
                event.kind,
                expected_payload,
                len(expected),
            )
        )
        actual.append(
            TraceEvent(
                event.run_id,
                event.step_id,
                event.causal_id,
                event.kind,
                actual_payload,
                len(actual),
            )
        )
    divergence = compare_events(expected, actual, context=context)
    return {
        "schema_version": 1,
        "run_id": events[0].run_id if events else None,
        "event_count": len(events),
        "decision_count": len(actual),
        "report": divergence.as_dict(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent-trace-replay")
    parser.add_argument("trace", help="versioned JSONL trace file, or - for stdin")
    parser.add_argument("--context", type=int, default=2, help="events around first divergence")
    args = parser.parse_args(argv)
    try:
        text = (
            sys.stdin.read() if args.trace == "-" else Path(args.trace).read_text(encoding="utf-8")
        )
        events = load_jsonl(text)
        result = replay_report(events, context=args.context)
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
