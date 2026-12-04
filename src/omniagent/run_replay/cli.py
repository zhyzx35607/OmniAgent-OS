"""CLI commands for creating and replaying saved task-graph runs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .runner import create_run, list_steps, plan_replay, replay_run, show_run


def add_subcommands(commands: argparse._SubParsersAction) -> None:
    create = commands.add_parser("create", help="execute and save a workflow run")
    create.add_argument("--workflow", required=True, type=Path)
    _stores(create)

    list_parser = commands.add_parser("list", help="list the replayable steps in a saved run")
    list_parser.add_argument("run_id")
    list_parser.add_argument("--runs", type=Path, default=Path("omniagent-runs"))

    plan = commands.add_parser("plan", help="inspect a replay boundary before execution")
    plan.add_argument("run_id")
    plan.add_argument("--step", required=True, help="step to edit and replay from")
    plan.add_argument("--input", required=True, help="replacement input as a JSON value")
    _stores(plan)

    show = commands.add_parser("show", help="show saved step inputs, results, and artifacts")
    show.add_argument("run_id")
    _stores(show)

    replay = commands.add_parser("replay", help="edit a step input and run its downstream steps")
    replay.add_argument("run_id")
    replay.add_argument("--step", required=True, help="step to edit and replay from")
    replay.add_argument("--input", required=True, help="replacement input as a JSON value")
    _stores(replay)


def _stores(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--runs", type=Path, default=Path("omniagent-runs"))
    parser.add_argument("--artifacts", type=Path, default=Path("omniagent-artifacts"))


def run_command(args: argparse.Namespace) -> None:
    try:
        if args.run_replay_command == "create":
            result = create_run(args.workflow, runs=args.runs, artifacts=args.artifacts)
        elif args.run_replay_command == "list":
            result = list_steps(args.run_id, runs=args.runs)
        elif args.run_replay_command == "plan":
            try:
                edited_input: Any = json.loads(args.input)
            except json.JSONDecodeError as error:
                raise ValueError("--input must be a valid JSON value") from error
            result = plan_replay(
                args.run_id,
                step_id=args.step,
                edited_input=edited_input,
                runs=args.runs,
                artifacts=args.artifacts,
            )
        elif args.run_replay_command == "show":
            result = show_run(args.run_id, runs=args.runs, artifacts=args.artifacts)
        else:
            try:
                edited_input: Any = json.loads(args.input)
            except json.JSONDecodeError as error:
                raise ValueError("--input must be a valid JSON value") from error
            result = replay_run(
                args.run_id,
                step_id=args.step,
                edited_input=edited_input,
                runs=args.runs,
                artifacts=args.artifacts,
            )
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(
            json.dumps({"error": str(error)}, ensure_ascii=False, sort_keys=True),
            file=sys.stderr,
        )
        raise SystemExit(2) from error


def add_run_replay_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser("run-replay", help="replay a saved run from an edited step")
    subcommands = parser.add_subparsers(dest="run_replay_command", required=True)
    add_subcommands(subcommands)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent run-replay")
    commands = parser.add_subparsers(dest="run_replay_command", required=True)
    add_subcommands(commands)
    args = parser.parse_args(argv)
    try:
        run_command(args)
    except SystemExit as error:
        return int(error.code)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
