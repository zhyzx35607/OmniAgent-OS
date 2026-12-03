"""Package-local planning, execution, and verification commands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .executor import execute_synthetic
from .manifest import StepManifest
from .planner import plan_reexecution


def _read_json(path: str | None, fallback: Any = None) -> Any:
    if path is None:
        return fallback
    with Path(path).open(encoding="utf-8") as stream:
        return json.load(stream)


def _bundle(path: str) -> tuple[list[StepManifest], dict[str, Any]]:
    value = _read_json(path)
    raw_steps = value.get("steps") if isinstance(value, dict) else None
    if not isinstance(raw_steps, list):
        raise ValueError("workflow JSON must contain a steps array")
    return [StepManifest.from_dict(step) for step in raw_steps], value


def _options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("workflow", help="JSON file containing versioned step manifests")
    parser.add_argument("--changed-inputs", help="JSON object keyed by step ID")
    parser.add_argument("--tool-versions", help="JSON object keyed by tool name")
    parser.add_argument("--policy-fingerprints", help="JSON object keyed by step ID")
    parser.add_argument("--artifacts", help="JSON object mapping artifact keys to SHA-256 digests")
    parser.add_argument("--safe-replay-contract", action="append", default=[])
    parser.add_argument("--output", help="write JSON result to this file")


def _write(value: Any, path: str | None) -> None:
    rendered = json.dumps(value, sort_keys=True, indent=2)
    if path:
        Path(path).write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


def _shared_args(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "current_inputs": _read_json(args.changed_inputs, {}),
        "tool_versions": _read_json(args.tool_versions, {}),
        "policy_fingerprints": _read_json(args.policy_fingerprints, {}),
        "available_artifacts": _read_json(args.artifacts),
        "safe_replay_contracts": args.safe_replay_contract,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="selective-reexecution")
    commands = parser.add_subparsers(dest="command", required=True)
    plan_parser = commands.add_parser("plan", help="show invalidation and execution plan")
    _options(plan_parser)
    execute_parser = commands.add_parser("execute", help="execute selected pure synthetic steps")
    _options(execute_parser)
    verify_parser = commands.add_parser("verify", help="compare selected execution to full replay")
    _options(verify_parser)
    verify_parser.add_argument("--strict", action="store_true",
                               help="fail if selected outputs differ from full replay")
    args = parser.parse_args(argv)

    try:
        steps, _ = _bundle(args.workflow)
        options = _shared_args(args)
        if args.command == "plan":
            result = plan_reexecution(steps, **options).to_dict()
        elif args.command == "execute":
            plan, artifacts = execute_synthetic(steps, **options)
            result = {"plan": plan.to_dict(), "artifacts": dict(sorted(artifacts.items()))}
        else:
            from .oracle import full_reexecution_oracle

            plan, artifacts = execute_synthetic(steps, **options)
            full_artifacts = full_reexecution_oracle(
                steps,
                current_inputs=options["current_inputs"],
                tool_versions=options["tool_versions"],
                policy_fingerprints=options["policy_fingerprints"],
            )
            expected = {key: value for step in steps for key, value in step.outputs.items()}
            recorded_match = all(
                full_artifacts.get(key) == value for key, value in expected.items()
            )
            selected_match = artifacts == full_artifacts
            result = {
                "plan": plan.to_dict(),
                "selected_artifacts": dict(sorted(artifacts.items())),
                "full_reexecution_artifacts": dict(sorted(full_artifacts.items())),
                "matches_full_reexecution": selected_match,
                "recorded_outputs_match_full_reexecution": recorded_match,
            }
            if args.strict and not selected_match:
                _write(result, args.output)
                return 1
        _write(result, args.output)
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
        print(f"selective-reexecution: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
