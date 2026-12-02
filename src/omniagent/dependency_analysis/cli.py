"""JSONL dependency graph analyzer."""

from __future__ import annotations

import argparse
import sys

from .core import replay_lines


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-dependency-analysis")
    parser.add_argument("--max-nodes", type=int, default=10_000)
    parser.add_argument("--max-edges", type=int, default=50_000)
    args = parser.parse_args()
    if args.max_nodes < 1 or args.max_edges < 1:
        parser.error("graph limits must be positive")
    for result in replay_lines(sys.stdin.read().splitlines(), args.max_nodes, args.max_edges):
        print(result)


if __name__ == "__main__":
    main()
