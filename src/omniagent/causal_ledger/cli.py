"""Validate, normalize, and inspect bounded causal-ledger JSONL files."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .ledger import CausalLedger, Diagnostic, import_jsonl


def _diagnostics_json(diagnostics: tuple[Diagnostic, ...]) -> str:
    return json.dumps({"diagnostics": [item.to_dict() for item in diagnostics]},
                      sort_keys=True, separators=(",", ":"))


def _read_bounded(path: Path, max_input_bytes: int) -> bytes:
    if type(max_input_bytes) is not int or max_input_bytes < 1:
        raise ValueError("max_input_bytes must be positive")
    with path.open("rb") as source:
        return source.read(max_input_bytes + 1)


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-causal-ledger")
    subcommands = parser.add_subparsers(dest="command", required=True)
    for command in ("validate", "normalize", "timeline"):
        subcommand = subcommands.add_parser(command)
        subcommand.add_argument("ledger")
        subcommand.add_argument("--max-input-bytes", type=int, default=16 * 1024 * 1024)
        subcommand.add_argument("--max-events", type=int, default=100_000)
        if command == "timeline":
            subcommand.add_argument("run_id")
    args = parser.parse_args()
    try:
        raw = _read_bounded(Path(args.ledger), args.max_input_bytes)
        result = import_jsonl(raw, max_input_bytes=args.max_input_bytes,
                              max_events=args.max_events)
    except (OSError, ValueError, TypeError) as error:
        diagnostic = Diagnostic("input_error", "", str(error))
        print(_diagnostics_json((diagnostic,)), file=sys.stderr)
        raise SystemExit(2) from error
    ledger = CausalLedger(result.events)
    if args.command == "validate":
        if result.diagnostics:
            print(_diagnostics_json(result.diagnostics), file=sys.stderr)
            raise SystemExit(2)
        print(json.dumps({"valid": True, "events": len(result.events)}, sort_keys=True))
    elif args.command == "normalize":
        sys.stdout.buffer.write(ledger.export_jsonl())
        if result.diagnostics:
            print(_diagnostics_json(result.diagnostics), file=sys.stderr)
            raise SystemExit(2)
    else:
        try:
            timeline = ledger.timeline(args.run_id)
        except ValueError:
            print(_diagnostics_json(result.diagnostics), file=sys.stderr)
            raise SystemExit(2) from None
        output = {"run_id": args.run_id, "actors": {
            actor: [{"event_id": event.event_id, "sequence": event.sequence,
                     "kind": event.kind.value}
                    for event in events]
            for actor, events in timeline.items()}}
        print(json.dumps(output, sort_keys=True, separators=(",", ":")))
        if result.diagnostics:
            print(_diagnostics_json(result.diagnostics), file=sys.stderr)
            raise SystemExit(2)


if __name__ == "__main__":
    main()
