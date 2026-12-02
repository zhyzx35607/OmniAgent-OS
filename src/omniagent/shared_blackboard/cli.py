"""Import, export, query, publish, and replay shared blackboard state."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .core import BlackboardConflict, SharedBlackboard


def _emit(value: Any) -> None:
    print(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent-blackboard")
    parser.add_argument("--store", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    publish = commands.add_parser("publish")
    for name in ("task-id", "key", "agent-id", "source"):
        publish.add_argument(f"--{name}", required=True)
    publish.add_argument("--value", required=True, help="JSON value")
    publish.add_argument("--expected-revision", type=int, required=True)
    publish.add_argument("--timestamp")
    query = commands.add_parser("query")
    query.add_argument("--task-id")
    query.add_argument("--key")
    query.add_argument("--author")
    query.add_argument("--version", type=int)
    query.add_argument("--offset", type=int, default=0)
    query.add_argument("--limit", type=int, default=100)
    commands.add_parser("export")
    commands.add_parser("replay")
    imported = commands.add_parser("import")
    imported.add_argument("--input", required=True, help="JSONL file, or - for stdin")
    args = parser.parse_args(argv)
    try:
        if args.command == "import":
            raw = sys.stdin.buffer.read() if args.input == "-" else open(args.input, "rb").read()
            board = SharedBlackboard.import_stream(args.store, raw)
            _emit({"status": "ok", "records": len(board.replay())})
        else:
            board = SharedBlackboard(args.store)
            if args.command == "publish":
                record = board.publish(args.task_id, args.key, json.loads(args.value),
                    expected_revision=args.expected_revision, agent_id=args.agent_id,
                    source=args.source, timestamp=args.timestamp)
                _emit({"status": "ok", "record": record.to_dict()})
            elif args.command == "query":
                _emit({"records": [item.to_dict() for item in board.query(
                    task_id=args.task_id, key=args.key, author=args.author, version=args.version,
                    offset=args.offset, limit=args.limit)]})
            elif args.command == "export":
                sys.stdout.buffer.write(board.export())
            else:
                _emit({"records": [item.to_dict() for item in board.replay()]})
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        details = error.to_dict() if isinstance(error, BlackboardConflict) else {
            "code": "invalid_request", "message": str(error)}
        _emit({"status": "error", "error": details})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
