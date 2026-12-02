"""Ingest and verify canonical tool-audit JSONL chains."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .chain import canonical_line, load_jsonl, verify_chain


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-tool-audit")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest", help="validate and emit canonical JSONL records")
    ingest.add_argument("input")
    verify = commands.add_parser("verify", help="verify chain links and emit mismatch evidence")
    verify.add_argument("input")
    args = parser.parse_args()
    try:
        records = load_jsonl(Path(args.input).read_bytes())
        result = verify_chain(records)
    except (OSError, ValueError) as error:
        evidence = {"valid": False, "records": 0, "broken_index": 0, "reason": str(error),
                    "expected_previous_hash": None, "actual_previous_hash": None}
        print(json.dumps(evidence, sort_keys=True, separators=(",", ":")), file=sys.stderr)
        raise SystemExit(2) from error
    if args.command == "verify":
        print(json.dumps(result.to_dict(), sort_keys=True, separators=(",", ":")))
        if not result.valid:
            raise SystemExit(2)
        return
    if not result.valid:
        print(json.dumps(result.to_dict(), sort_keys=True, separators=(",", ":")), file=sys.stderr)
        raise SystemExit(2)
    sys.stdout.buffer.write(b"".join(canonical_line(record) for record in records))


if __name__ == "__main__":
    main()
