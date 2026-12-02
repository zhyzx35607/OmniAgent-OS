"""Read bounded JSONL traces and print a deterministic analysis summary."""

import argparse
import json
import sys

from .core import load_jsonl, reconstruct


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-trace-causality")
    parser.add_argument("--max-events", type=int, default=100_000)
    parser.add_argument("--max-payload-bytes", type=int, default=1_048_576)
    args = parser.parse_args()
    try:
        events = load_jsonl(sys.stdin.read().splitlines(), args.max_events,
                            args.max_payload_bytes)
        print(json.dumps(reconstruct(events).summary(), sort_keys=True))
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
