"""Bounded deterministic JSONL usage replay command."""

from __future__ import annotations

import argparse
import json
import sys

from .model import replay


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-metering-replay")
    parser.add_argument("input", nargs="?", default="-")
    parser.add_argument("--max-records", type=int, default=100_000)
    args = parser.parse_args()
    stream = sys.stdin.buffer if args.input == "-" else open(args.input, "rb")
    try:
        result = replay(stream, max_records=args.max_records)
    except (ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    finally:
        if stream is not sys.stdin.buffer:
            stream.close()
    sys.stdout.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()
