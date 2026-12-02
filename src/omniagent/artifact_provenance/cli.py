"""Ingest event JSONL and emit content-addressed graph or verification reports."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .graph import GraphBuilder


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent-artifact-provenance")
    parser.add_argument("events", help="run-event JSONL file")
    parser.add_argument("--verify", action="store_true", help="emit integrity report")
    parser.add_argument("--lineage", help="emit ancestors for an artifact identity")
    parser.add_argument("--direction", choices=("ancestors", "descendants"), default="ancestors")
    parser.add_argument("--max-depth", type=int, default=32)
    parser.add_argument("--limit", type=int, default=1000)
    args = parser.parse_args(argv)
    try:
        builder = GraphBuilder()
        lines = Path(args.events).read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, 1):
            if not line.strip():
                raise ValueError(f"line {number}: blank event")
            try:
                builder.ingest(json.loads(
                    line, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value))
                ))
            except (ValueError, TypeError, KeyError) as error:
                raise ValueError(f"line {number}: {error}") from error
        graph = builder.graph
        if args.verify:
            print(json.dumps(graph.verify(), sort_keys=True, separators=(",", ":")))
        elif args.lineage:
            print(json.dumps({"artifact_id": args.lineage,
                              "direction": args.direction,
                              "lineage": [item.artifact_id for item in
                                            graph.lineage(args.lineage, args.direction,
                                                          max_depth=args.max_depth,
                                                          limit=args.limit)]},
                             sort_keys=True, separators=(",", ":")))
        else:
            sys.stdout.write(graph.export_jsonl())
        return 0
    except (OSError, UnicodeDecodeError, ValueError, KeyError) as error:
        print(json.dumps({"error": str(error)}, sort_keys=True, separators=(",", ":")),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
