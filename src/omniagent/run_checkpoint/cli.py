"""Bounded JSON CLI for validating and planning checkpoint restore."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .model import MAX_DOCUMENT_BYTES, Checkpoint
from .planner import plan_restore
from .store import CheckpointStore


def _read_document(path: Path) -> Any:
    raw = path.read_bytes()
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ValueError("input exceeds maximum size")
    try:
        return json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid JSON input: {error}") from error


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-run-checkpoint")
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="verify and print a stored checkpoint")
    inspect.add_argument("store", type=Path)
    inspect.add_argument("digest")
    validate = commands.add_parser("validate", help="validate a checkpoint JSON document")
    validate.add_argument("document", type=Path)
    restore = commands.add_parser("restore", help="validate compatibility and plan resumed tasks")
    restore.add_argument("document", type=Path)
    restore.add_argument("--run-id", required=True)
    restore.add_argument("--graph-fingerprint", required=True)
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            result = CheckpointStore(args.store).inspect(args.digest)
        else:
            checkpoint = Checkpoint.from_dict(_read_document(args.document))
            if args.command == "validate":
                result = {"valid": True, "run_id": checkpoint.run_id,
                          "schema_version": checkpoint.schema_version}
            else:
                result = plan_restore(
                    checkpoint, run_id=args.run_id,
                    graph_fingerprint=args.graph_fingerprint,
                ).to_dict()
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        if args.command == "restore" and not result["accepted"]:
            raise SystemExit(2)
    except (OSError, ValueError) as error:
        print(
            json.dumps({"error": str(error)}, sort_keys=True, separators=(",", ":")),
            file=sys.stderr,
        )
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
