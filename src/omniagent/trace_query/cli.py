"""Command line interface for bounded agent trace queries."""

from __future__ import annotations

import argparse
import json
import sys

from .engine import TraceIndex, TraceQueryError, load_jsonl
from .model import Query


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-trace-query")
    parser.add_argument("trace")
    parser.add_argument("--format", choices=("json", "summary"), default="json")
    parser.add_argument("--start", type=float)
    parser.add_argument("--end", type=float)
    parser.add_argument("--agent", action="append", default=[])
    parser.add_argument("--tool", action="append", default=[])
    parser.add_argument("--outcome", action="append", default=[])
    parser.add_argument("--limit", type=int, default=1000)
    args = parser.parse_args()
    try:
        records, diagnostics = load_jsonl(args.trace)
        index = TraceIndex(records, diagnostics)
        query = index.query(Query(args.start, args.end, tuple(args.agent), tuple(args.tool),
                                  tuple(args.outcome), args.limit))
        result = {"query": query, "critical_path": index.critical_path(),
                  "diagnostics": index.diagnostics}
        if args.format == "summary":
            duration = result["critical_path"]["duration"]
            print(f"{query['aggregates']['count']} records, critical path {duration:.6g}s")
        else:
            print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    except (OSError, TraceQueryError, ValueError) as error:
        encoded_error = json.dumps(
            {"error": str(error)}, sort_keys=True, separators=(",", ":")
        )
        print(encoded_error, file=sys.stderr)
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
