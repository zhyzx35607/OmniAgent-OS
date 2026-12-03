"""Package-local plan, safe synthetic execute, verify, and benchmark commands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .bench import benchmark
from .model import Plan
from .planner import plan_reexecution
from .synthetic import generate_workflow
from .verify import verify


def _document(path: str) -> dict[str, Any]:
    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("input document must be a JSON object")
    return value


def _plan(args: argparse.Namespace) -> Plan:
    document = _document(args.manifests)
    changes = document.get("changes", {})
    if not isinstance(changes, dict):
        raise ValueError("changes must be a JSON object")
    plan = plan_reexecution(
        document.get("manifests", []),
        external_artifacts=document.get("external_artifacts"),
        available_artifacts=document.get("available_artifacts"),
        **changes,
    )
    return plan


def _execute(args: argparse.Namespace) -> dict[str, Any]:
    workflow = generate_workflow(args.seed, args.steps)
    changed, changes = workflow.with_changes(
        seed=args.seed + 1000, change_fraction=args.change_fraction
    )
    plan = plan_reexecution(
        workflow.manifests, external_artifacts=workflow.external_artifacts, **changes
    )
    if not plan.valid:
        raise ValueError(f"cannot execute an invalid plan: {plan.diagnostics}")
    outputs = changed.run_selective(plan, workflow.run_full())
    return {
        "plan": plan.as_dict(),
        "executed_steps": list(plan.reexecute_steps),
        "outputs": outputs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    plan_parser = commands.add_parser("plan", help="plan from a JSON manifest document")
    plan_parser.add_argument("manifests", help="manifest JSON file, or - for stdin")

    execute_parser = commands.add_parser(
        "execute", help="run a deterministic synthetic workflow through the selective plan"
    )
    execute_parser.add_argument("--seed", type=int, default=41)
    execute_parser.add_argument("--steps", type=int, default=16)
    execute_parser.add_argument("--change-fraction", type=float, default=0.2)

    verify_parser = commands.add_parser("verify", help="compare selective outputs to full runs")
    verify_parser.add_argument("--seed", type=int, default=41)
    verify_parser.add_argument("--graphs", type=int, default=200)
    verify_parser.add_argument("--compare-full-reexecution", action="store_true")

    bench_parser = commands.add_parser("bench", help="benchmark synthetic selective execution")
    bench_parser.add_argument("--steps", type=int, default=10_000)
    bench_parser.add_argument("--change-fraction", type=float, default=0.01)
    bench_parser.add_argument("--assert-identical-outputs", action="store_true")

    args = parser.parse_args(argv)
    exit_code = 0
    try:
        if args.command == "plan":
            plan = _plan(args)
            result = plan.as_dict()
            if not plan.valid:
                exit_code = 2
        elif args.command == "execute":
            result = _execute(args)
        elif args.command == "verify":
            result = verify(seed=args.seed, graphs=args.graphs,
                            compare_full_reexecution=args.compare_full_reexecution)
        else:
            result = benchmark(steps=args.steps, change_fraction=args.change_fraction,
                               assert_identical_outputs=args.assert_identical_outputs)
    except (OSError, ValueError, AssertionError, json.JSONDecodeError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}, sort_keys=True),
              file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
