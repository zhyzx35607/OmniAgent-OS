"""CLI commands for creating and replaying saved task-graph runs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .runner import (
    create_run,
    list_steps,
    plan_replay,
    plan_saved_replay,
    replay_run,
    replay_saved_run,
    show_run,
)


def add_subcommands(commands: argparse._SubParsersAction) -> None:
    create = commands.add_parser("create", help="执行工作流并保存运行记录")
    _localize_groups(create)
    create.add_argument(
        "--workflow", required=True, type=Path, metavar="工作流文件", help="工作流定义文件"
    )
    _stores(create)

    list_parser = commands.add_parser("list", help="列出已保存运行中可重放的步骤")
    _localize_groups(list_parser)
    list_parser.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    list_parser.add_argument(
        "--runs", type=Path, default=Path("omniagent-runs"), metavar="目录", help="运行记录目录"
    )

    plan = commands.add_parser("plan", help="执行前预览已保存运行的重放计划")
    _localize_groups(plan)
    plan.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    plan.add_argument("--step", metavar="步骤ID", help="从此步骤开始重放（兼容边界模式）")
    plan.add_argument(
        "--input",
        action="append",
        metavar="JSON值",
        help="JSON 输入值；完整运行重放使用 TASK=JSON，指定 --step 时仅传入一个 JSON 值",
    )
    _stores(plan)

    show = commands.add_parser("show", help="查看已保存的步骤输入、结果和产物")
    _localize_groups(show)
    show.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    _stores(show)

    replay = commands.add_parser("replay", help="使用修改后的输入重放已保存的运行")
    _localize_groups(replay)
    replay.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    replay.add_argument("--step", metavar="步骤ID", help="从此步骤开始重放（兼容边界模式）")
    replay.add_argument(
        "--input",
        action="append",
        metavar="JSON值",
        help="JSON 输入值；完整运行重放使用 TASK=JSON，指定 --step 时仅传入一个 JSON 值",
    )
    _stores(replay)


def _localize_groups(parser: argparse.ArgumentParser) -> None:
    parser._positionals.title = "位置参数"
    parser._optionals.title = "选项"
    parser._option_string_actions["--help"].help = "显示此帮助信息并退出"


def _stores(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--runs", type=Path, default=Path("omniagent-runs"), metavar="目录", help="运行记录目录"
    )
    parser.add_argument(
        "--artifacts",
        type=Path,
        default=Path("omniagent-artifacts"),
        metavar="目录",
        help="产物目录",
    )


def _input_overrides(items: list[str] | None) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    for item in items or []:
        task_id, separator, encoded = item.partition("=")
        if not separator or not task_id or not encoded:
            raise ValueError("full-run --input expects TASK=JSON")
        if task_id in overrides:
            raise ValueError(f"duplicate input override for task {task_id!r}")
        try:
            overrides[task_id] = json.loads(encoded)
        except json.JSONDecodeError as error:
            raise ValueError(f"input for task {task_id!r} must be valid JSON") from error
    return overrides


def _boundary_input(items: list[str] | None) -> Any:
    if not items or len(items) != 1:
        raise ValueError("boundary replay needs exactly one --input JSON value")
    try:
        return json.loads(items[0])
    except json.JSONDecodeError as error:
        raise ValueError("--input must be a valid JSON value") from error


def run_command(args: argparse.Namespace) -> None:
    try:
        if args.run_replay_command == "create":
            result = create_run(args.workflow, runs=args.runs, artifacts=args.artifacts)
        elif args.run_replay_command == "list":
            result = list_steps(args.run_id, runs=args.runs)
        elif args.run_replay_command == "plan":
            if args.step:
                result = plan_replay(
                    args.run_id,
                    step_id=args.step,
                    edited_input=_boundary_input(args.input),
                    runs=args.runs,
                    artifacts=args.artifacts,
                )
            else:
                result = plan_saved_replay(
                    args.run_id,
                    input_overrides=_input_overrides(args.input),
                    runs=args.runs,
                )
        elif args.run_replay_command == "show":
            result = show_run(args.run_id, runs=args.runs, artifacts=args.artifacts)
        else:
            if args.step:
                result = replay_run(
                    args.run_id,
                    step_id=args.step,
                    edited_input=_boundary_input(args.input),
                    runs=args.runs,
                    artifacts=args.artifacts,
                )
            else:
                result = replay_saved_run(
                    args.run_id,
                    input_overrides=_input_overrides(args.input),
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
    parser = commands.add_parser("run-replay", help="从指定步骤重放已保存的工作流运行")
    _localize_groups(parser)
    subcommands = parser.add_subparsers(dest="run_replay_command", required=True)
    add_subcommands(subcommands)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent run-replay")
    _localize_groups(parser)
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
