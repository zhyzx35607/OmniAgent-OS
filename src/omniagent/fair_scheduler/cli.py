"""Bounded JSONL replay CLI for fair admission decisions."""

from __future__ import annotations

import argparse
import json
import sys

from .core import AdmissionConfig, TenantPolicy, canonical_json, replay_lines
from .workload import compare_workload, seeded_workload


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-fair-scheduler")
    parser.add_argument("--input", default="-", help="event JSONL path (default: stdin)")
    parser.add_argument("--capacity", type=int, required=True)
    parser.add_argument("--tenant", action="append", default=[], metavar="NAME:WEIGHT:LIMIT")
    parser.add_argument("--aging-interval", type=float, default=1.0)
    parser.add_argument("--aging-boost", type=float, default=1.0)
    parser.add_argument("--max-events", type=int, default=100_000)
    parser.add_argument("--max-line-bytes", type=int, default=1_048_576)
    parser.add_argument("--max-queue", type=int, default=10_000)
    parser.add_argument("--seed", type=int, help="generate and compare a seeded workload")
    parser.add_argument("--runs-per-tenant", type=int, default=100)
    args = parser.parse_args()
    policies: dict[str, TenantPolicy] = {}
    for spec in args.tenant:
        try:
            name, weight, limit = spec.rsplit(":", 2)
            policies[name] = TenantPolicy(float(weight), int(limit))
        except (ValueError, TypeError):
            parser.error(f"invalid --tenant {spec!r}; expected NAME:WEIGHT:LIMIT")
    try:
        if args.seed is not None:
            lines = seeded_workload(args.seed, args.runs_per_tenant)
            print(canonical_json(compare_workload(lines, args.capacity)), end="")
            return
        config = AdmissionConfig(args.capacity, policies, args.aging_interval, args.aging_boost,
                                 args.max_events, args.max_line_bytes, args.max_queue)
        if args.input == "-":
            lines = sys.stdin.read().splitlines()
        else:
            with open(args.input, encoding="utf-8") as source:
                lines = source.read().splitlines()
        print(canonical_json(replay_lines(lines, config)), end="")
    except (ValueError, OSError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
