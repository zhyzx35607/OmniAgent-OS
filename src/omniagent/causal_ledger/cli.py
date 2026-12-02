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
        raw = Path(args.ledger).read_bytes()
        result = import_jsonl(raw, max_input_bytes=args.max_input_bytes,
                              max_events=args.max_events)
    except (OSError, ValueError, TypeError) as error:
        print(json.dumps({"diagnostics": [{"code": "input_error", "event_id": "",
                                           "detail": str(error)}]}, sort_keys=True),
              file=sys.stderr)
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
    else:
        timeline = ledger.timeline(args.run_id)
        output = {"run_id": args.run_id, "actors": {
            actor: [event.event_id for event in events]
            for actor, events in timeline.items()}}
        print(json.dumps(output, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
