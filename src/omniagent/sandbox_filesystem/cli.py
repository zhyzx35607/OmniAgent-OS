"""Replay filesystem operations from a JSONL stream."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .broker import Quotas, replay


def main() -> int:
    parser = argparse.ArgumentParser(prog="omniagent-sandbox-filesystem")
    parser.add_argument("root", help="immutable backing directory")
    parser.add_argument("operations", help="JSONL operation file, or - for stdin")
    parser.add_argument("--max-bytes", type=int, default=4_194_304)
    parser.add_argument("--max-files", type=int, default=128)
    parser.add_argument("--max-operations", type=int, default=10_000)
    args = parser.parse_args()
    quotas = Quotas(args.max_bytes, args.max_files, args.max_operations)
    try:
        stream = (sys.stdin if args.operations == "-"
                  else Path(args.operations).open(encoding="utf-8"))
        with stream if stream is not sys.stdin else _null_context(stream) as source:
            records = [json.loads(line) for line in source if line.strip()]
        sys.stdout.write(replay(args.root, records, quotas))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    return 0


class _null_context:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, *_args):
        return False


if __name__ == "__main__":
    raise SystemExit(main())
