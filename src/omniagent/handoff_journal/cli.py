"""Machine-readable handoff journal commands."""

from __future__ import annotations

import argparse
import json
from typing import Any

from .core import Conflict, HandoffJournal, Manifest


def _emit(value: dict[str, Any]) -> None:
    print(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent-handoff")
    parser.add_argument("--journal", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare")
    for name in ("operation-id", "task-id", "from-agent", "to-agent", "expected-owner"):
        prepare.add_argument(f"--{name}", required=True)
    prepare.add_argument("--manifest", default="{}", help="inline context JSON")
    prepare.add_argument("--artifact", action="append", default=[], help="artifact reference JSON")
    for command in ("accept", "commit", "abort"):
        item = commands.add_parser(command)
        item.add_argument("--operation-id", required=True)
        item.add_argument("--task-id", required=True)
        if command == "accept":
            item.add_argument("--agent-id", required=True)
    commands.add_parser("inspect")
    args = parser.parse_args(argv)
    try:
        journal = HandoffJournal(args.journal)
        if args.command == "inspect":
            _emit({"version": 1, "operation": "inspect", "state": journal.inspect().to_dict()})
            return 0
        if args.command == "prepare":
            manifest = Manifest(
                json.loads(args.manifest), tuple(json.loads(v) for v in args.artifact)
            )
            event_data = {
                "operation_id": args.operation_id,
                "task_id": args.task_id,
                "from_agent": args.from_agent,
                "to_agent": args.to_agent,
                "expected_owner": args.expected_owner,
                "manifest": manifest.to_dict(),
            }
        else:
            event_data = {"operation_id": args.operation_id, "task_id": args.task_id}
            if args.command == "accept":
                event_data["agent_id"] = args.agent_id
        state = journal.record(args.command, **event_data)
        _emit({"version": 1, "operation": args.command, "status": "ok", "state": state.to_dict()})
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        details = (
            error.to_dict()
            if isinstance(error, Conflict)
            else {"code": "invalid_request", "message": str(error)}
        )
        _emit({"version": 1, "operation": args.command, "status": "error", "error": details})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
