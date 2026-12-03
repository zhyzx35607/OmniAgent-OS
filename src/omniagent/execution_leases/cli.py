"""Command-line entry point for lease schedule verification and simulation."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

from omniagent.execution_leases.simulation import simulate, verify_schedules


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m omniagent.execution_leases")
    commands = parser.add_subparsers(dest="command", required=True)

    verify = commands.add_parser("verify", help="run deterministic lease schedules")
    verify.add_argument("--seed", type=int, default=7319)
    verify.add_argument("--schedules", type=int, default=500)

    run = commands.add_parser("simulate", help="run the multi-worker fault simulator")
    run.add_argument("--workers", type=int, default=18)
    run.add_argument("--tasks", type=int, default=10_000)
    run.add_argument("--seed", type=int, default=7319)
    run.add_argument("--inject-expiry", action="store_true")
    run.add_argument("--restart-authority", action="store_true")
    run.add_argument("--assert-no-stale-commits", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "verify":
            result: dict[str, Any] = {
                "version": 1,
                "seed": arguments.seed,
                **verify_schedules(arguments.seed, arguments.schedules),
            }
        else:
            result = simulate(
                workers=arguments.workers,
                tasks=arguments.tasks,
                seed=arguments.seed,
                inject_expiry=arguments.inject_expiry,
                restart_authority=arguments.restart_authority,
                assert_no_stale_commits=arguments.assert_no_stale_commits,
            )
    except (ValueError, AssertionError) as error:
        print(json.dumps({"error": str(error)}, sort_keys=True), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
