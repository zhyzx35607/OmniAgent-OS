"""Stable JSONL ingestion and trace graph inspection commands."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from .graph import (
    critical_path,
    deterministic_topological_order,
    failed_tool_attribution,
    fan_out,
    latency_decomposition,
    validate_trace,
)
from .model import TraceEvent, dump_jsonl, load_jsonl

DEFAULT_MAX_EVENTS = 100_000
DEFAULT_MAX_LINE_BYTES = 1_048_576
DEFAULT_MAX_INPUT_BYTES = 64 * 1024 * 1024


def _read_input(
    source: str, max_input_bytes: int, *, recover_tail: bool = False
) -> tuple[str, bool]:
    if max_input_bytes < 1:
        raise ValueError("max-input-bytes must be positive")
    if source == "-":
        raw = sys.stdin.buffer.read(max_input_bytes + 1)
    else:
        with Path(source).open("rb") as stream:
            raw = stream.read(max_input_bytes + 1)
    if len(raw) > max_input_bytes:
        raise ValueError(f"input exceeds {max_input_bytes} bytes")
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError as error:
        if recover_tail:
            end = len(raw.rstrip(b"\r\n"))
            last_record_start = raw.rfind(b"\n", 0, end) + 1
            if error.start >= last_record_start:
                try:
                    return raw[:last_record_start].decode("utf-8"), True
                except UnicodeDecodeError:
                    pass
        raise ValueError("input must be UTF-8 JSONL") from error


def _load_events(args: argparse.Namespace) -> list[TraceEvent]:
    text, args.recovered_tail = _read_input(
        args.source, args.max_input_bytes, recover_tail=args.recover_tail
    )

    def parse_and_validate(value: str) -> tuple[list[TraceEvent], list[str]]:
        parsed = load_jsonl(
            value,
            max_events=args.max_events,
            max_line_bytes=args.max_line_bytes,
        )
        parsed_run_ids = sorted({event.run_id for event in parsed})
        for current_run_id in parsed_run_ids:
            validate_trace(
                [event for event in parsed if event.run_id == current_run_id],
                allow_open=not args.require_terminal,
            )
        return parsed, parsed_run_ids

    try:
        events, run_ids = parse_and_validate(text)
    except ValueError as error:
        if (
            not args.recover_tail
            or args.recovered_tail
            or not text
            or "exceeds" in str(error)
            or "limits must be positive" in str(error)
        ):
            raise
        rows = text.splitlines(keepends=True)
        last_record = next(
            (index for index in range(len(rows) - 1, -1, -1) if rows[index].strip()), None
        )
        if last_record is None:
            raise
        recovered = "".join(row for index, row in enumerate(rows) if index != last_record)
        events, run_ids = parse_and_validate(recovered)
        args.recovered_tail = True
    if args.run_id is not None:
        events = [event for event in events if event.run_id == args.run_id]
        if not events:
            raise ValueError(f"run {args.run_id!r} was not found")
    elif len(run_ids) > 1 and args.command != "ingest":
        raise ValueError("input contains multiple runs; select one with --run-id")
    return events


def _write_jsonl(destination: str, events: list[TraceEvent]) -> None:
    output = dump_jsonl(events)
    if destination == "-":
        sys.stdout.write(output)
        return
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
        ) as stream:
            temporary = stream.name
            stream.write(output)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def _run_report(events: list[TraceEvent]) -> dict[str, Any]:
    ordered = deterministic_topological_order(events)
    path = critical_path(ordered)
    decomposition = latency_decomposition(ordered)
    return {
        "schema_version": 1,
        "run_id": ordered[0].run_id if ordered else None,
        "event_count": len(ordered),
        "tail_recovered": False,
        "step_count": len({event.step_id for event in ordered if event.step_id is not None}),
        "span_count": len({event.span_id for event in ordered if event.span_id is not None}),
        "attempt_count": len({
            (event.step_id, event.tool_name, event.attempt)
            for event in ordered
            if event.step_id is not None
            and event.tool_name is not None
            and event.attempt is not None
        }),
        "terminal_states": dict(sorted(Counter(
            event.terminal_state for event in ordered if event.terminal_state is not None
        ).items())),
        "critical_path": path.as_dict(),
        "fan_out": [item.as_dict() for item in fan_out(ordered)],
        "failed_tool_attribution": [item.as_dict() for item in failed_tool_attribution(ordered)],
        "latency_decomposition": decomposition.as_dict(),
    }


def _add_input_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("source", help="trace JSONL file, or - for stdin")
    parser.add_argument("--run-id", help="select a run when the input contains several")
    parser.add_argument("--require-terminal", action="store_true")
    parser.add_argument(
        "--recover-tail",
        action="store_true",
        help="discard one invalid final JSONL record (crash-tail recovery)",
    )
    parser.add_argument("--max-events", type=int, default=DEFAULT_MAX_EVENTS)
    parser.add_argument("--max-line-bytes", type=int, default=DEFAULT_MAX_LINE_BYTES)
    parser.add_argument("--max-input-bytes", type=int, default=DEFAULT_MAX_INPUT_BYTES)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="omniagent-trace-graph")
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest", help="validate and canonicalize trace JSONL")
    _add_input_options(ingest)
    ingest.add_argument("--output", "-o", default="-", help="canonical JSONL destination")

    replay = commands.add_parser("replay", help="emit events in deterministic causal order")
    _add_input_options(replay)

    summary = commands.add_parser("summary", help="summarize run timing and tool failures")
    _add_input_options(summary)

    critical = commands.add_parser("critical-path", help="inspect the longest span path")
    _add_input_options(critical)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.max_events < 1 or args.max_line_bytes < 1:
            raise ValueError("max-events and max-line-bytes must be positive")
        events = _load_events(args)
        if args.command == "ingest":
            _write_jsonl(args.output, events)
            if args.output == "-":
                return 0
            result = {"schema_version": 1, "accepted_events": len(events), "run_ids": sorted({
                event.run_id for event in events
            }), "tail_recovered": args.recovered_tail}
        elif args.command == "replay":
            ordered = deterministic_topological_order(events)
            result = {
                "schema_version": 1,
                "run_id": ordered[0].run_id if ordered else None,
                "event_count": len(ordered),
                "tail_recovered": args.recovered_tail,
                "events": [event.as_dict() for event in ordered],
            }
        elif args.command == "summary":
            result = _run_report(events)
            result["tail_recovered"] = args.recovered_tail
        else:
            result = {
                "schema_version": 1,
                "run_id": events[0].run_id if events else None,
                "tail_recovered": args.recovered_tail,
                **critical_path(deterministic_topological_order(events)).as_dict(),
            }
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
