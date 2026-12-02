"""Machine-readable JSONL ingest and provenance query commands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .graph import ProvenanceGraph


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-provenance-graph")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest", help="validate, merge, and emit canonical JSONL")
    ingest.add_argument("inputs", nargs="+")
    query = commands.add_parser("query", help="query bounded artifact lineage")
    query.add_argument("ledger")
    query.add_argument("operation", choices=("ancestors", "descendants", "shortest"))
    query.add_argument("node_id")
    query.add_argument("target_id", nargs="?")
    query.add_argument("--max-depth", type=int, default=32)
    query.add_argument("--limit", type=int, default=1000)
    args = parser.parse_args()
    try:
        graph = ProvenanceGraph()
        if args.command == "ingest":
            for name in args.inputs:
                graph.merge(ProvenanceGraph.from_jsonl(Path(name).read_bytes()).records())
            sys.stdout.write(graph.export_jsonl())
            return
        graph = ProvenanceGraph.from_jsonl(Path(args.ledger).read_bytes())
        if args.operation == "shortest":
            if args.target_id is None:
                parser.error("shortest requires TARGET_ID")
            nodes = graph.shortest_lineage(args.node_id, args.target_id, max_depth=args.max_depth)
            result = {
                "operation": "shortest",
                "nodes": [node.node_id for node in nodes],
                "found": bool(nodes),
            }
        else:
            nodes = graph.lineage(
                args.node_id, args.operation, max_depth=args.max_depth, limit=args.limit
            )
            result = {"operation": args.operation, "nodes": [node.node_id for node in nodes]}
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    except (OSError, UnicodeDecodeError, ValueError, KeyError) as error:
        print(
            json.dumps({"error": str(error)}, sort_keys=True, separators=(",", ":")),
            file=sys.stderr,
        )
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
