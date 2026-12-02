"""JSONL ingestion and summary command for causal traces."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TextIO

from .engine import reconstruct
from .model import TraceEvent


def load_jsonl(
    stream: TextIO, *, max_events: int = 100_000, max_payload_bytes: int = 1_048_576
) -> list[TraceEvent]:
    events: list[TraceEvent] = []
    for line_number, line in enumerate(stream, 1):
        if not line.strip():
            continue
        if len(line.encode("utf-8")) > max_payload_bytes:
            raise ValueError(f"line {line_number} exceeds {max_payload_bytes} bytes")
        if len(events) >= max_events:
            raise ValueError(f"trace exceeds {max_events} events")
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"line {line_number} must be an object")
        events.append(TraceEvent.from_dict(value))
    return events


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent-trace-causality")
    parser.add_argument("trace", help="JSONL trace path, or - for stdin")
    parser.add_argument("--max-events", type=int, default=100_000)
    parser.add_argument("--max-payload-bytes", type=int, default=1_048_576)
    args = parser.parse_args(argv)
    if args.max_events < 1 or args.max_payload_bytes < 1:
        parser.error("limits must be positive")
    try:
        if args.trace == "-":
            events = load_jsonl(
                sys.stdin, max_events=args.max_events, max_payload_bytes=args.max_payload_bytes
            )
        else:
            with Path(args.trace).open(encoding="utf-8") as stream:
                events = load_jsonl(
                    stream, max_events=args.max_events, max_payload_bytes=args.max_payload_bytes
                )
        print(json.dumps(reconstruct(events).as_dict(), sort_keys=True, separators=(",", ":")))
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
