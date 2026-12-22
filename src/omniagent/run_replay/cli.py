"""CLI commands for creating and replaying saved task-graph runs."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any

from ..run_comparison import (
    RunComparisonStore,
    render_run_logs_json,
    render_run_logs_markdown,
)
from .runner import (
    create_run,
    export_run_artifacts,
    list_steps,
    plan_replay,
    plan_saved_replay,
    preview_resume_run,
    render_run_summary,
    replay_run,
    replay_saved_run,
    resume_run,
    retry_failed_run,
    run_timeline,
    show_run,
)

_RESUME_STATUS_LABELS = {
    "pending": "等待中",
    "ready": "就绪",
    "running": "运行中",
    "succeeded": "成功",
    "failed": "失败",
    "cancelled": "已取消",
    "skipped": "已跳过",
    "timed_out": "超时",
}

_HISTORY_STATUS_LABELS = {
    "pending": "等待中",
    "ready": "就绪",
    "running": "运行中",
    "succeeded": "成功",
    "failed": "失败",
    "cancelled": "已取消",
    "skipped": "已跳过",
    "timed_out": "超时",
    "unknown": "未知",
}

_COMPARISON_STATUS_LABELS = {
    **_HISTORY_STATUS_LABELS,
    "awaiting_approval": "等待审批",
    "awaiting_human_input": "等待人工输入",
    "missing": "缺失",
}

_COMPARISON_CHANGE_LABELS = {
    "changed": "有变化",
    "added": "新增",
    "removed": "已移除",
    "unchanged": "未变化",
}

_COMPARISON_FIELD_LABELS = {
    "step": "步骤",
    "status": "状态",
    "input": "输入",
    "output": "输出",
    "duration": "耗时",
}


def add_subcommands(commands: argparse._SubParsersAction) -> None:
    create = commands.add_parser("create", help="执行工作流并保存运行记录")
    _localize_groups(create)
    create.add_argument(
        "--workflow", required=True, type=Path, metavar="工作流文件", help="工作流定义文件"
    )
    create.add_argument(
        "--summary", action="store_true", help="显示易读运行摘要而非 JSON"
    )
    create.add_argument(
        "--summary-output", type=Path, metavar="文件", help="保存易读运行摘要"
    )
    _stores(create)

    list_parser = commands.add_parser("list", help="列出已保存运行中可重放的步骤")
    _localize_groups(list_parser)
    list_parser.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    list_parser.add_argument(
        "--runs", type=Path, default=Path("omniagent-runs"), metavar="目录", help="运行记录目录"
    )

    timeline = commands.add_parser("timeline", help="查看已保存运行的步骤时间线")
    _localize_groups(timeline)
    timeline.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    timeline.add_argument(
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

    show = commands.add_parser(
        "show", help="查看步骤结果及实际存在的产物名称、大小和位置"
    )
    _localize_groups(show)
    show.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    _stores(show)

    summary = commands.add_parser("summary", help="查看已保存运行的易读摘要")
    _localize_groups(summary)
    summary.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    summary.add_argument(
        "--output", type=Path, metavar="文件", help="将摘要保存到 UTF-8 文件"
    )
    _stores(summary)

    export = commands.add_parser("export", help="导出已保存运行的 JSON 或 Markdown 报告")
    _localize_groups(export)
    export.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    export.add_argument(
        "--format",
        choices=("json", "markdown", "timeline-markdown"),
        default="json",
        help="选择 JSON、Markdown 或时间线 Markdown 输出，默认为 JSON",
    )
    export.add_argument("--output", type=Path, metavar="文件", help="将导出内容保存到 UTF-8 文件")
    _stores(export)

    export_artifacts = commands.add_parser(
        "export-artifacts", help="将实际存在的运行产物复制到指定目录，不覆盖同名文件"
    )
    _localize_groups(export_artifacts)
    export_artifacts.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    export_artifacts.add_argument(
        "--output",
        type=Path,
        required=True,
        metavar="目录",
        help="目标目录；同名文件会跳过并保留原文件",
    )
    _stores(export_artifacts)

    history = commands.add_parser("history", help="列出可用于比较的已保存工作流运行")
    _localize_groups(history)
    history.add_argument(
        "--runs", type=Path, default=Path("omniagent-runs"), metavar="目录", help="运行记录目录"
    )
    history.add_argument(
        "--artifacts",
        type=Path,
        default=Path("omniagent-artifacts"),
        metavar="目录",
        help="产物目录",
    )
    history.add_argument(
        "--name", metavar="关键词", help="按任务或工作流名称、ID 不区分大小写地筛选"
    )
    history.add_argument("--status", metavar="状态", help="按运行状态筛选")
    history.add_argument(
        "--from", dest="start", metavar="ISO时间", help="筛选此时间及之后的运行"
    )
    history.add_argument(
        "--to", dest="end", metavar="ISO时间", help="筛选此时间及之前的运行"
    )
    history.add_argument(
        "--format", choices=("text", "json"), default="json", help="选择易读文本或 JSON 输出"
    )

    logs = commands.add_parser(
        "logs", aliases=("filter",), help="筛选已保存运行的步骤日志"
    )
    _localize_groups(logs)
    logs.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    _stores(logs)
    logs.add_argument(
        "--step", action="append", default=[], dest="step_ids", metavar="步骤ID",
        help="只显示指定步骤；可重复使用",
    )
    logs.add_argument(
        "--steps", action="append", default=[], metavar="步骤ID", nargs="+",
        help="只显示指定步骤；可重复使用",
    )
    logs.add_argument("--status", metavar="状态", help="按步骤状态筛选")
    logs.add_argument(
        "--keyword", action="append", default=[], metavar="关键词",
        help="按步骤 ID、输入、输出或错误中的关键词筛选；可重复使用",
    )
    logs.add_argument(
        "--format", choices=("json", "markdown"), default="json",
        help="选择 JSON 或 Markdown 输出",
    )
    logs.add_argument(
        "--output", type=Path, metavar="文件", help="将筛选结果保存到 UTF-8 文件",
    )

    compare = commands.add_parser(
        "compare", help="以首个运行为基准，按步骤比较两次或多次已保存的工作流运行"
    )
    _localize_groups(compare)
    compare.add_argument("left_run_id", metavar="左侧运行ID", help="第一次执行的运行 ID")
    compare.add_argument("right_run_id", metavar="右侧运行ID", help="第二次执行的运行 ID")
    compare.add_argument(
        "additional_run_ids", nargs="*", metavar="其他运行ID", help="其他待比较的运行 ID"
    )
    _stores(compare)
    compare.add_argument(
        "--format",
        choices=("text", "markdown", "json"),
        default="text",
        help="选择易读文本、Markdown 或 JSON 输出",
    )
    compare.add_argument(
        "--output",
        type=Path,
        metavar="文件",
        help="将 Markdown 比较报告保存到 UTF-8 文件（需配合 --format markdown）",
    )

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

    rerun = commands.add_parser(
        "rerun",
        help="沿用历史运行的原始参数创建一次新运行",
        description="从历史记录读取工作流和原始输入，完整重跑并创建关联的新运行；不修改来源记录。",
        epilog=(
            "示例（先从历史记录取得运行 ID）：\n"
            "  omniagent run-replay history --status failed --format text\n"
            "  omniagent run-replay history --status succeeded --format text\n"
            "  omniagent run-replay rerun <运行ID> --runs omniagent-runs "
            "--artifacts omniagent-artifacts"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _localize_groups(rerun)
    rerun.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    rerun.add_argument(
        "--input",
        action="append",
        metavar="TASK=JSON",
        help="覆盖指定步骤的输入；可重复指定",
    )
    _stores(rerun)

    retry_failed = commands.add_parser(
        "retry-failed",
        help="为已保存运行中的失败步骤创建一次关联重试",
        description="基于已保存运行创建关联的新运行，仅重试失败步骤；来源运行记录保持不变。",
        epilog=(
            "示例（先从失败记录中取得运行 ID）：\n"
            "  omniagent run-replay history --status failed --format text\n"
            "  omniagent run-replay retry-failed <运行ID> "
            "--runs omniagent-runs --artifacts omniagent-artifacts"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _localize_groups(retry_failed)
    retry_failed.add_argument("run_id", metavar="运行ID", help="已保存失败运行的 ID")
    retry_failed.add_argument(
        "--yes",
        action="store_true",
        help="跳过确认提示并执行重试",
    )
    retry_failed.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="选择易读文本或机器可读 JSON 输出",
    )
    _stores(retry_failed)

    resume = commands.add_parser(
        "resume",
        help="从已保存的进度恢复工作流运行",
        description="预览或恢复已保存运行的工作流进度。",
        epilog=(
            "示例（请将占位运行 ID 替换为实际 ID）：\n"
            "  RUN_ID=替换为失败运行编号\n"
            "  # 只读预览续跑计划\n"
            "  omniagent run-replay resume \"$RUN_ID\" --preview\n"
            "  # 查看计划并确认后正式续跑\n"
            "  omniagent run-replay resume \"$RUN_ID\"\n"
            "  # 自动化执行时显式跳过确认\n"
            "  omniagent run-replay resume \"$RUN_ID\" --yes"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _localize_groups(resume)
    resume.add_argument("run_id", metavar="运行ID", help="已保存运行的 ID")
    resume.add_argument(
        "--preview",
        action="store_true",
        help="只读预览续跑计划；不执行步骤、不修改运行记录或产物",
    )
    resume.add_argument(
        "--yes",
        action="store_true",
        help="跳过确认提示并重试计划中的失败步骤",
    )
    _stores(resume)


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
            raise ValueError("完整运行重放时，--input 格式应为 TASK=JSON。")
        if task_id in overrides:
            raise ValueError(f"任务 {task_id!r} 的输入覆盖项重复。")
        try:
            overrides[task_id] = json.loads(encoded)
        except json.JSONDecodeError as error:
            raise ValueError(f"任务 {task_id!r} 的输入必须是有效 JSON。") from error
    return overrides


def _boundary_input(items: list[str] | None) -> Any:
    if not items or len(items) != 1:
        raise ValueError("边界模式重放必须且只能提供一个 --input JSON 值。")
    try:
        return json.loads(items[0])
    except json.JSONDecodeError as error:
        raise ValueError("--input 必须是有效的 JSON 值。") from error


def run_command(args: argparse.Namespace) -> None:
    try:
        if args.run_replay_command == "create":
            result = create_run(args.workflow, runs=args.runs, artifacts=args.artifacts)
            if args.summary or args.summary_output is not None:
                detail = show_run(
                    result["run_id"], runs=args.runs, artifacts=args.artifacts
                )
                _print_run_summary(detail, args.summary_output)
                return
        elif args.run_replay_command in {"logs", "filter"}:
            step_ids = [*args.step_ids]
            for group in args.steps:
                step_ids.extend(group)
            result = RunComparisonStore(args.runs, args.artifacts).filter_run_logs(
                args.run_id,
                step_ids=step_ids,
                status=args.status,
                keywords=args.keyword,
            )
            if args.format == "json":
                rendered = render_run_logs_json(result)
            else:
                rendered = render_run_logs_markdown(result)
            if args.output is None:
                print(rendered)
            else:
                try:
                    args.output.write_text(rendered + "\n", encoding="utf-8")
                except (OSError, ValueError) as error:
                    raise ValueError(f"无法保存筛选日志到 {args.output}：{error}") from error
                print(f"已保存筛选日志：{args.output}")
            return
        elif args.run_replay_command == "history":
            result = RunComparisonStore(args.runs, args.artifacts).list_runs(
                name=args.name,
                status=args.status,
                start=args.start,
                end=args.end,
            )
            if args.format == "text":
                print(_render_history(result, args.runs, args.artifacts))
                return
            if not result:
                print("未找到符合条件的运行记录。", file=sys.stderr)
        elif args.run_replay_command == "export":
            from ..run_reports import render_run_report, render_timeline_report

            try:
                if args.format == "timeline-markdown":
                    result = run_timeline(args.run_id, runs=args.runs)
                else:
                    result = show_run(args.run_id, runs=args.runs, artifacts=args.artifacts)
            except ValueError as error:
                if str(error) != f"saved run {args.run_id} was not found":
                    raise
                history_command = shlex.join(
                    ["omniagent", "run-replay", "history", "--runs", str(args.runs)]
                )
                export_command = shlex.join(
                    [
                        "omniagent",
                        "run-replay",
                        "export",
                        args.run_id,
                        "--runs",
                        str(args.runs),
                        "--format",
                        args.format,
                        "--output",
                        f"{args.run_id}.{'json' if args.format == 'json' else 'md'}",
                    ]
                )
                raise ValueError(
                    f"未找到运行记录：{args.run_id}。先运行 `{history_command}` "
                    f"查看可用运行 ID，再执行 `{export_command}`。"
                ) from error
            rendered = (
                render_timeline_report(result)
                if args.format == "timeline-markdown"
                else render_run_report(result, args.format)
            )
            if args.output is None:
                print(rendered)
                return
            output = args.output.expanduser()
            source = args.runs / f"{args.run_id}.json"
            if output.resolve() == source.resolve() or (
                output.exists() and source.exists() and output.samefile(source)
            ):
                raise ValueError("导出目标不能覆盖原运行记录。")
            try:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(rendered.rstrip() + "\n", encoding="utf-8")
            except (OSError, ValueError) as error:
                raise ValueError(f"无法保存运行记录到 {output}：{error}") from error
            print(f"已导出运行记录：{output}")
            return
        elif args.run_replay_command == "export-artifacts":
            try:
                result = export_run_artifacts(
                    args.run_id,
                    runs=args.runs,
                    artifacts=args.artifacts,
                    output_directory=args.output,
                )
            except ValueError as error:
                if str(error) != f"saved run {args.run_id} was not found":
                    raise
                raise ValueError(f"未找到运行记录：{args.run_id}。") from error

            artifact_count = result["artifact_count"]
            if artifact_count:
                print(f"已导出运行 {args.run_id} 的 {artifact_count} 个产物。")
            else:
                print(f"运行 {args.run_id} 没有可导出的产物。")
            for item in result["skipped_conflicts"]:
                print(f"目标已存在同名文件，未覆盖：{item['path']}")
            for item in result["missing_artifacts"]:
                print(f"源产物不存在或无法读取，已跳过：{item['path']}")
            print("文件清单：")
            for path in result["files"]:
                print(f"- {path}")
            return
        elif args.run_replay_command == "compare":
            if args.output is not None and args.format != "markdown":
                raise ValueError("--output 仅支持 --format markdown。")
            run_ids = [args.left_run_id, args.right_run_id, *args.additional_run_ids]
            seen_run_ids = set()
            for run_id in run_ids:
                if run_id in seen_run_ids:
                    raise ValueError(f"运行 ID 不可重复：{run_id}。")
                seen_run_ids.add(run_id)
            try:
                store = RunComparisonStore(args.runs, args.artifacts)
                result = (
                    store.compare_many(run_ids)
                    if args.additional_run_ids
                    else store.compare(args.left_run_id, args.right_run_id)
                )
            except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
                message = _comparison_error_message(error, *run_ids)
                raise ValueError(message) from error
            if args.format == "text":
                print(
                    _render_many_comparison_markdown(result)
                    if args.additional_run_ids
                    else _render_comparison(result)
                )
                return
            if args.format == "markdown":
                report = (
                    _render_many_comparison_markdown(result)
                    if args.additional_run_ids
                    else _render_comparison_markdown(result)
                )
                if args.output is None:
                    print(report)
                else:
                    try:
                        args.output.write_text(report + "\n", encoding="utf-8")
                    except OSError as error:
                        raise ValueError(
                            f"无法保存 Markdown 比较报告到 {args.output}：{error}"
                        ) from error
                    print(f"已保存 Markdown 比较报告：{args.output}")
                return
        elif args.run_replay_command == "list":
            result = list_steps(args.run_id, runs=args.runs)
        elif args.run_replay_command == "timeline":
            result = run_timeline(args.run_id, runs=args.runs)
            print(_render_run_timeline(result))
            return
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
        elif args.run_replay_command == "summary":
            result = show_run(args.run_id, runs=args.runs, artifacts=args.artifacts)
            _print_run_summary(result, args.output)
            return
        elif args.run_replay_command == "rerun":
            source = show_run(args.run_id, runs=args.runs, artifacts=args.artifacts)
            replay = replay_saved_run(
                args.run_id,
                input_overrides=_input_overrides(args.input),
                runs=args.runs,
                artifacts=args.artifacts,
            )
            rerun = show_run(
                replay["replay_run_id"], runs=args.runs, artifacts=args.artifacts
            )
            print(_render_rerun_summary(source, rerun))
            return
        elif args.run_replay_command == "resume":
            source = show_run(args.run_id, runs=args.runs, artifacts=args.artifacts)
            source_status = source.get("status")
            if source_status == "running":
                print(
                    f"运行 {args.run_id} 仍在运行中，不能重复续跑；"
                    "请等待当前执行结束后再查看状态。",
                    file=sys.stderr,
                )
                raise SystemExit(2)
            if source_status == "succeeded":
                print(
                    f"运行 {args.run_id} 已完成，无需续跑；请使用 show 查看已保存结果。",
                    file=sys.stderr,
                )
                raise SystemExit(2)
            if args.preview:
                result = preview_resume_run(
                    args.run_id, runs=args.runs
                )
                print(_render_resume_preview(result))
                return
            preview = preview_resume_run(args.run_id, runs=args.runs)
            print(_render_resume_preview(preview), file=sys.stderr)
            if not args.yes and not _confirm_resume(stream=sys.stderr):
                print(
                    json.dumps(
                        {"cancelled": True, "run_id": args.run_id},
                        ensure_ascii=False,
                        indent=2,
                        sort_keys=True,
                    )
                )
                return
            result = resume_run(
                args.run_id,
                runs=args.runs,
                artifacts=args.artifacts,
                on_step=_render_resume_progress,
            )
        elif args.run_replay_command == "retry-failed":
            source = show_run(args.run_id, runs=args.runs, artifacts=args.artifacts)
            preview = preview_resume_run(args.run_id, runs=args.runs)
            preview_text = _render_retry_preview(source, preview)
            preview_stream = sys.stderr if args.format == "json" else sys.stdout
            print(preview_text, file=preview_stream)

            if not args.yes and not _confirm_retry(
                stream=preview_stream,
            ):
                if args.format == "json":
                    print(json.dumps(
                        {"cancelled": True, "original_run_id": args.run_id},
                        ensure_ascii=False,
                        indent=2,
                        sort_keys=True,
                    ))
                else:
                    print("已取消，未创建新运行。")
                return

            retry = retry_failed_run(
                args.run_id,
                runs=args.runs,
                artifacts=args.artifacts,
                on_step=_render_retry_progress,
            )
            result = {
                **retry,
                **show_run(
                    retry["retry_run_id"], runs=args.runs, artifacts=args.artifacts
                ),
            }
            if args.format == "text":
                print(_render_retry_result(result, retry))
                return
            result["original_run_id"] = args.run_id
            result["retry_run_id"] = retry["retry_run_id"]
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


def _print_run_summary(run: dict[str, Any], output: Path | None = None) -> None:
    summary = render_run_summary(run) + "\n"
    if output is not None:
        try:
            output.write_text(summary, encoding="utf-8")
        except (OSError, ValueError) as error:
            raise ValueError(f"无法保存运行摘要到 {output}：{error}") from error
    print(summary, end="")


def _render_run_timeline(timeline: dict[str, Any]) -> str:
    run_id = timeline.get("run_id", "未知")
    status = str(timeline.get("status", "unknown"))
    status_label = _HISTORY_STATUS_LABELS.get(status, status)
    lines = [
        "运行时间线",
        f"运行 ID：{run_id}",
        f"运行状态：{status_label}（{status}）",
        "顺序 | 步骤 ID | 状态 | 开始时间 | 耗时",
    ]

    steps = timeline.get("steps", [])
    if not isinstance(steps, list):
        steps = []
    ordered_steps = sorted(
        steps,
        key=lambda step: (
            step.get("start_order") is None,
            step.get("start_order") if isinstance(step.get("start_order"), (int, float)) else 0,
            str(step.get("step_id", "")),
        ),
    )
    missing_time_steps = []
    incomplete_step_ids = []
    for step in ordered_steps:
        order = step.get("start_order")
        started_at = step.get("started_at")
        if started_at is None:
            started_at = step.get("step_started_at")
        duration_ms = step.get("duration_ms")
        step_id = str(step.get("step_id", "未知"))
        step_status = str(step.get("status", "unknown"))
        step_status_label = _HISTORY_STATUS_LABELS.get(step_status, step_status)
        if started_at is None or order is None:
            missing_time_steps.append(step_id)
        if duration_ms is None:
            missing_time_steps.append(step_id)
        if _timeline_record_incomplete(step):
            incomplete_step_ids.append(step_id)
        if isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool):
            duration = f"{duration_ms / 1000:.3f} 秒"
        else:
            duration = "未记录"
        lines.append(
            f"{order if order is not None else '未记录'} | {step_id} | "
            f"{step_status_label}（{step_status}） | "
            f"{started_at if started_at is not None else '未记录'} | {duration}"
        )

    missing_step_ids = timeline.get("missing_steps", [])
    if isinstance(missing_step_ids, list) and missing_step_ids:
        lines.append("记录缺少步骤：" + "、".join(str(step_id) for step_id in missing_step_ids))
    if _timeline_record_incomplete(timeline):
        lines.append("提示：运行记录不完整，以上时间线可能只包含部分步骤。")
    if missing_time_steps:
        missing_time_steps = list(dict.fromkeys(missing_time_steps))
        lines.append(
            "提示：部分时间线字段未记录（可能是旧记录）；按“未记录”显示，未推测时间："
            + "、".join(missing_time_steps)
        )
    if incomplete_step_ids:
        lines.append(
            "提示：以下步骤记录不完整：" + "、".join(dict.fromkeys(incomplete_step_ids))
        )
    if not ordered_steps:
        lines.append("未记录步骤时间线。")
        if _timeline_record_incomplete(timeline):
            lines.append("提示：运行记录不完整，无法展示全部步骤。")
    return "\n".join(lines)


def _timeline_record_incomplete(record: dict[str, Any]) -> bool:
    for key in ("record_complete", "timeline_complete", "is_complete"):
        if record.get(key) is False:
            return True
    for key in ("record_completeness", "record_integrity", "integrity"):
        value = record.get(key)
        if isinstance(value, str) and value.lower() in {"incomplete", "partial", "missing"}:
            return True
    return False


def _render_rerun_summary(source: dict[str, Any], rerun: dict[str, Any]) -> str:
    lines = ["工作流重跑摘要"]
    for label, run in (("来源", source), ("新", rerun)):
        status = str(run.get("status", "unknown"))
        status_label = _HISTORY_STATUS_LABELS.get(status, status)
        lines.extend((
            f"{label}运行 ID：{run.get('run_id', '未知')}",
            f"{label}运行状态：{status_label}（{status}）",
            f"{label}运行关键输出：",
        ))
        summary_lines = render_run_summary(run).splitlines()
        output_start = summary_lines.index("关键输出：") + 1
        output_end = next(
            (index for index in range(output_start, len(summary_lines))
             if summary_lines[index].startswith("失败步骤：")),
            len(summary_lines),
        )
        lines.extend(summary_lines[output_start:output_end] or ["- 暂无已完成输出"])

        artifact_paths = run.get("已生成成果路径", [])
        if artifact_paths:
            lines.append(f"{label}运行生成成果路径：")
            lines.extend(f"- {path}" for path in artifact_paths)
        else:
            artifact_refs = [
                step.get("output_artifact")
                for step in run.get("steps", [])
                if step.get("output_artifact")
            ]
            if artifact_refs:
                lines.append(f"{label}运行产物引用位置：")
                lines.extend(f"- {artifact_ref}" for artifact_ref in artifact_refs)
            else:
                lines.append(f"{label}运行产物目录：无可读取的文件产物")
    return "\n".join(lines)


def _render_resume_progress(step: dict[str, Any]) -> None:
    step_id = step.get("task_id", step.get("step_id", "未知"))
    state = step.get("state", step.get("status", "未知"))
    label = _RESUME_STATUS_LABELS.get(str(state), str(state))
    print(f"恢复进度：步骤 {step_id}，状态：{label}", file=sys.stderr, flush=True)


def _render_retry_progress(step: dict[str, Any]) -> None:
    step_id = step.get("task_id", step.get("step_id", "未知"))
    state = step.get("state", step.get("status", "未知"))
    label = _RESUME_STATUS_LABELS.get(str(state), str(state))
    print(f"重试进度：步骤 {step_id}，状态：{label}", file=sys.stderr, flush=True)


def _confirm_retry(*, stream: Any = sys.stdout) -> bool:
    print("确认创建关联重试？[y/N] ", end="", file=stream, flush=True)
    response = sys.stdin.readline()
    return response.strip().lower() in {"y", "yes"}


def _confirm_resume(*, stream: Any = sys.stderr) -> bool:
    print("确认重试上述失败步骤并继续？[y/N] ", end="", file=stream, flush=True)
    response = sys.stdin.readline()
    return response.strip().lower() in {"y", "yes"}


def _render_retry_preview(
    source: dict[str, Any], preview: dict[str, Any]
) -> str:
    workflow = source.get("workflow", {})
    tasks = workflow.get("tasks", []) if isinstance(workflow, dict) else []
    configured_by_id = {
        task.get("id"): task.get("payload", {})
        for task in tasks
        if isinstance(task, dict) and isinstance(task.get("id"), str)
    }
    historical_by_id = {
        step.get("step_id"): step.get("input")
        for step in source.get("steps", [])
        if isinstance(step, dict) and isinstance(step.get("step_id"), str)
    }
    status = str(source.get("status", "unknown"))
    lines = [
        f"失败运行重试预览：运行 {source.get('run_id', '未知')}",
        f"工作流标识：{workflow.get('id', '未知') if isinstance(workflow, dict) else '未知'}",
        f"原运行状态：{_HISTORY_STATUS_LABELS.get(status, status)}（{status}）",
        "失败步骤及其下游将在新运行中执行，已成功步骤会复用。",
        "计划执行步骤：",
    ]
    execute_steps = preview.get("execute_steps", [])
    if execute_steps:
        for step_id in execute_steps:
            lines.append(f"  - {step_id}")
            lines.append(
                "    配置的任务 payload："
                + _format_preview_value(configured_by_id.get(step_id))
            )
            if step_id in historical_by_id:
                lines.append(
                    "    历史运行中解析出的输入："
                    + _format_preview_value(historical_by_id[step_id])
                )
            else:
                lines.append("    历史运行中解析出的输入：未记录")
    else:
        lines.append("  无")
    reuse_steps = preview.get("reuse_steps", [])
    lines.append("复用的成功步骤：")
    lines.extend(f"  - {step_id}" for step_id in reuse_steps)
    if not reuse_steps:
        lines.append("  无")
    lines.append(
        "历史解析输入仅供参考，重试时依赖输入会根据本次依赖步骤的结果重新解析。"
    )
    return "\n".join(lines)


def _format_preview_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _render_retry_result(
    run: dict[str, Any], retry: dict[str, Any]
) -> str:
    status = str(run.get("status", "unknown"))
    status_label = _HISTORY_STATUS_LABELS.get(status, status)
    lines = [
        f"来源运行 ID：{retry.get('original_run_id', '未知')}",
        f"新运行 ID：{retry.get('retry_run_id', run.get('run_id', '未知'))}",
        f"新运行状态：{status_label}（{status}）",
        "步骤结果：",
    ]
    for step in run.get("steps", []):
        step_id = step.get("step_id", "未知")
        step_status = str(step.get("status", "unknown"))
        step_label = _HISTORY_STATUS_LABELS.get(step_status, step_status)
        lines.append(f"  - {step_id}：{step_label}（{step_status}）")
        if step.get("output") is not None:
            lines.append(
                "    结果：" + _format_preview_value(step["output"])
            )
        if step.get("error"):
            lines.append(f"    错误：{step['error']}")
    return "\n".join(lines)


def _render_resume_preview(preview: dict[str, Any]) -> str:
    status = str(preview.get("source_status", preview.get("status", "未知")))
    lines = [
        f"续跑计划预览（只读）：运行 {preview.get('run_id', '未知')}",
        f"工作流标识：{preview.get('workflow_id', '未知')}",
        f"原运行状态：{_HISTORY_STATUS_LABELS.get(status, status)}",
        "未执行任何步骤，也未修改运行记录或产物。",
        "失败步骤（确认后将重试）：",
    ]
    failed_steps = preview.get("failed_steps", [])
    if failed_steps:
        lines.extend(
            f"  - {step.get('step_id', '未知')}：{step.get('reason', '未记录原因')}"
            for step in failed_steps
        )
    else:
        lines.append("  无")

    for title, keys in (
        (
            "本次将执行的步骤（失败步骤及其下游）",
            ("execute_steps", "pending_steps"),
        ),
        ("已完成并保留的步骤（不会重新执行）", ("reuse_steps", "completed_steps")),
        ("原记录中已跳过步骤（历史状态）", ("skipped_steps",)),
    ):
        step_ids = next((preview[key] for key in keys if key in preview), [])
        lines.append(f"{title}：")
        lines.extend(f"  - {step_id}" for step_id in step_ids)
        if not step_ids:
            lines.append("  无")
    return "\n".join(lines)


def _render_comparison(comparison: dict[str, Any]) -> str:
    """Render aligned step values while keeping the JSON form available for tooling."""
    left_status = str(comparison["left"].get("status", "unknown"))
    right_status = str(comparison["right"].get("status", "unknown"))
    summary = comparison["summary"]
    step_count = summary["step_count"]
    changed_steps = summary["changed_steps"]
    added_steps = summary["added_steps"]
    removed_steps = summary["removed_steps"]
    unchanged_steps = step_count - changed_steps - added_steps - removed_steps
    lines = [
        f"工作流运行比较：{comparison['left']['run_id']}  ↔  {comparison['right']['run_id']}",
        "运行状态："
        f"{_COMPARISON_STATUS_LABELS.get(left_status, left_status)}  ↔  "
        f"{_COMPARISON_STATUS_LABELS.get(right_status, right_status)}",
        f"运行总耗时：{_comparison_duration(comparison['left'].get('duration'))}  ↔  "
        f"{_comparison_duration(comparison['right'].get('duration'))}",
        f"运行详情：左 {comparison['left']['detail_url']} | 右 {comparison['right']['detail_url']}",
        "",
        f"比较摘要：{_comparison_summary_status(summary.get('status', 'unknown'))}",
        f"步骤总数：{step_count}，有变化：{changed_steps}，新增：{added_steps}，"
        f"移除：{removed_steps}，未变化：{unchanged_steps}",
        f"参数差异：{summary['parameter_differences']}",
        f"失败步骤：{summary['failures']}",
        "",
    ]
    for field, title in (("objective", "任务目标"), ("final_result", "最终结果")):
        values = comparison[field]
        lines.append(f"{title}：{'有差异' if values['changed'] else '相同'}")
        for side_name, label in (("left", "左"), ("right", "右")):
            value = values[side_name]
            if field == "final_result":
                rendered = (
                    json.dumps(value, ensure_ascii=False, sort_keys=True)
                )
            else:
                rendered = (
                    json.dumps(value, ensure_ascii=False, sort_keys=True)
                    if value is not None
                    else "未记录任务目标"
                )
            lines.append(f"  {label}：{rendered}")
        lines.append("")
    for step in comparison["steps"]:
        change_label = _COMPARISON_CHANGE_LABELS.get(step["change"], step["change"])
        lines.append(f"步骤 {step['step_id']}：{change_label}")
        if step["differences"]:
            differences = [
                _COMPARISON_FIELD_LABELS.get(field, field)
                for field in step["differences"]
            ]
            lines.append(f"  差异：{', '.join(differences)}")
        for side_name, label in (("left", "左"), ("right", "右")):
            value = step[side_name]
            if value is None:
                lines.append(f"  {label}：此运行中没有此步骤")
                continue
            lines.append(
                f"  {label}：状态="
                f"{_COMPARISON_STATUS_LABELS.get(value['status'], value['status'])}，"
                f"耗时={value['duration']} 秒，"
                f"详情={value['detail_url']}"
            )
            for field, field_label in (("input", "输入"), ("output", "输出")):
                encoded = (
                    json.dumps(value[field], ensure_ascii=False, sort_keys=True)
                    if value[f"{field}_available"]
                    else "不可用"
                )
                lines.append(f"    {field_label}：{encoded}")
        lines.append("")
    return "\n".join(lines).rstrip()


def _comparison_summary_status(status: str) -> str:
    if status == "changed":
        return "有差异"
    if status == "unchanged":
        return "相同"
    return _COMPARISON_STATUS_LABELS.get(status, status)


def _markdown_cell(value: Any) -> str:
    if isinstance(value, str):
        rendered = value
    else:
        rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return rendered.replace("|", "\\|").replace("\r\n", "<br>").replace("\n", "<br>")


def _comparison_duration(duration: Any) -> str:
    return "未记录" if duration is None else f"{duration} 秒"


def _comparison_step_markdown(value: dict[str, Any] | None) -> str:
    if value is None:
        return "此运行中没有此步骤"
    rendered = {
        "状态": _COMPARISON_STATUS_LABELS.get(value["status"], value["status"]),
        "耗时（秒）": value["duration"],
        "输入": value["input"] if value["input_available"] else "不可用",
        "输出": value["output"] if value["output_available"] else "不可用",
    }
    return _markdown_cell(rendered)


def _render_comparison_markdown(comparison: dict[str, Any]) -> str:
    left = comparison["left"]
    right = comparison["right"]
    summary = comparison["summary"]
    lines = [
        f"# 运行比较：{left['run_id']} ↔ {right['run_id']}",
        "",
        f"- 运行状态：{_HISTORY_STATUS_LABELS.get(left['status'], left['status'])} ↔ "
        f"{_HISTORY_STATUS_LABELS.get(right['status'], right['status'])}",
        f"- 运行总耗时：{_comparison_duration(left.get('duration'))} ↔ "
        f"{_comparison_duration(right.get('duration'))}",
        f"- 比较结果：{_comparison_summary_status(summary.get('status', 'unknown'))}",
        f"- 步骤：共 {summary['step_count']}，变化 {summary['changed_steps']}，"
        f"新增 {summary['added_steps']}，移除 {summary['removed_steps']}",
        f"- 参数差异：{summary['parameter_differences']}；失败步骤：{summary['failures']}",
        f"- 运行详情：[左]({left['detail_url']}) | [右]({right['detail_url']})",
        "",
        "## 目标与最终结果",
        "",
        "| 项目 | 差异 | 左侧 | 右侧 |",
        "| --- | --- | --- | --- |",
    ]
    for field, title in (("objective", "任务目标"), ("final_result", "最终结果")):
        values = comparison[field]
        lines.append(
            "| "
            + " | ".join(
                (
                    title,
                    "有差异" if values["changed"] else "相同",
                    _markdown_cell(values["left"]),
                    _markdown_cell(values["right"]),
                )
            )
            + " |"
        )
    lines.extend(
        (
            "",
            "## 步骤",
            "",
            "| 步骤 | 变化 | 差异字段 | 左侧状态、耗时、输入与输出 | 右侧状态、耗时、输入与输出 |",
            "| --- | --- | --- | --- | --- |",
        )
    )
    for step in comparison["steps"]:
        differences = ", ".join(
            _COMPARISON_FIELD_LABELS.get(field, field) for field in step["differences"]
        ) or "无"
        lines.append(
            "| "
            + " | ".join(
                (
                    _markdown_cell(step["step_id"]),
                    _COMPARISON_CHANGE_LABELS.get(step["change"], step["change"]),
                    _markdown_cell(differences),
                    _comparison_step_markdown(step["left"]),
                    _comparison_step_markdown(step["right"]),
                )
            )
            + " |"
        )
    return "\n".join(lines)


def _render_many_comparison_markdown(comparison: dict[str, Any]) -> str:
    runs = comparison["runs"]
    comparisons = comparison["comparisons"]
    headers = [
        run["run_id"] + ("（基准）" if index == 0 else "")
        for index, run in enumerate(runs)
    ]
    lines = [
        f"# 工作流运行比较（共 {len(runs)} 次）",
        "",
        f"- 基准运行：{comparison['baseline_run_id']}（所有差异均相对首个运行）",
        "",
        "## 运行概览",
        "",
        "| 项目 | " + " | ".join(_markdown_cell(header) for header in headers) + " |",
        "| --- | " + " | ".join("---" for run in runs) + " |",
    ]
    for title, values in (
        (
            "运行状态",
            [_COMPARISON_STATUS_LABELS.get(run["status"], run["status"]) for run in runs],
        ),
        (
            "总耗时（秒）",
            [run.get("duration") if run.get("duration") is not None else "未记录" for run in runs],
        ),
        (
            "任务目标",
            [
                run.get("objective") if run.get("objective") is not None else "未记录任务目标"
                for run in runs
            ],
        ),
        ("最终结果", [run["final_result"] for run in runs]),
        ("运行详情", [run["detail_url"] for run in runs]),
        (
            "比较摘要",
            ["基准运行"] + [
                _comparison_summary_status(item["summary"].get("status", "unknown"))
                for item in comparisons
            ],
        ),
        (
            "步骤差异",
            ["基准运行"] + [
                f"有变化：{item['summary']['changed_steps']}，"
                f"新增：{item['summary']['added_steps']}，"
                f"移除：{item['summary']['removed_steps']}"
                for item in comparisons
            ],
        ),
        (
            "任务目标差异",
            ["基准运行"]
            + ["有差异" if item["objective"]["changed"] else "相同" for item in comparisons],
        ),
        (
            "最终结果差异",
            ["基准运行"]
            + [
                "有差异" if item["final_result"]["changed"] else "相同"
                for item in comparisons
            ],
        ),
        (
            "参数差异",
            ["基准运行"] + [item["summary"]["parameter_differences"] for item in comparisons],
        ),
        ("失败步骤", ["基准运行"] + [item["summary"]["failures"] for item in comparisons]),
    ):
        row = " | ".join(_markdown_cell(value) for value in values)
        lines.append(f"| {title} | {row} |")
    lines.extend(
        (
            "",
            "## 按步骤对齐（相对基准）",
            "",
            "| 步骤 | " + " | ".join(_markdown_cell(header) for header in headers) + " |",
            "| --- | " + " | ".join("---" for run in runs) + " |",
        )
    )
    baseline_steps = {}
    step_ids = []
    candidate_steps = []
    for item in comparisons:
        candidate_steps.append({step["step_id"]: step for step in item["steps"]})
        for step in item["steps"]:
            step_id = step["step_id"]
            if step_id not in baseline_steps:
                step_ids.append(step_id)
                baseline_steps[step_id] = step["left"]
    for step_id in step_ids:
        cells = [_markdown_cell(step_id), _comparison_step_markdown(baseline_steps[step_id])]
        for steps in candidate_steps:
            step = steps.get(step_id)
            if step is None:
                cells.append("此运行中没有此步骤")
                continue
            differences = ", ".join(
                _COMPARISON_FIELD_LABELS.get(field, field) for field in step["differences"]
            ) or "无"
            change = _COMPARISON_CHANGE_LABELS.get(step["change"], step["change"])
            cells.append(
                _markdown_cell(f"{change}；差异字段：{differences}")
                + "<br>" + _comparison_step_markdown(step["right"])
            )
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _comparison_error_message(
    error: Exception, *run_ids: str
) -> str:
    message = str(error)
    if message == "run id must be a 32-character lowercase hexadecimal id":
        return "运行 ID 格式无效，应为 32 位小写十六进制字符串。"
    if isinstance(error, json.JSONDecodeError):
        return "运行记录文件不是有效的 JSON，无法完成比较。"
    for run_id in run_ids:
        if message == f"saved run {run_id} was not found":
            return f"未找到运行记录 {run_id}。"
        if message == f"saved run {run_id} has an invalid run record":
            return f"运行记录 {run_id} 无效或已损坏。"
    if isinstance(error, OSError):
        return "无法读取运行记录或比较所需的文件。"
    return "运行记录内容无效或无法比较。"


def _render_history(
    runs: list[dict[str, Any]], runs_dir: Path, artifacts_dir: Path
) -> str:
    if not runs:
        return "未找到符合条件的运行记录。"

    lines = [f"运行历史（共 {len(runs)} 条）"]
    for run in runs:
        workflow_name = (
            run.get("workflow_name")
            or run.get("name")
            or run.get("workflow_id")
            or "未知工作流"
        )
        status = str(run.get("status", "unknown"))
        status_label = _HISTORY_STATUS_LABELS.get(status, status)
        created_at = (
            run.get("created_at")
            or run.get("started_at")
            or run.get("start_time")
            or "未知"
        )
        kind = {
            "original": "原始运行",
            "replay": "重放运行",
            "retry": "重试运行",
        }.get(str(run.get("kind", "")), run.get("kind", "未知"))
        lines.append(
            f"- 工作流：{workflow_name} | 状态：{status_label} | 创建时间：{created_at}"
        )
        lines.append(
            f"  运行 ID：{run.get('run_id', '未知')} | 类型：{kind} | "
            f"步骤数：{run.get('step_count', '未知')} | 详情：{run.get('detail_url', '未知')}"
        )
        source_run_id = run.get("source_run_id")
        if isinstance(source_run_id, str) and source_run_id:
            lines.append(f"  来源运行 ID：{source_run_id}")
        lines.append(f"  结果摘要：{_render_history_result_summary(run, status_label)}")
        show_command = shlex.join(
            [
                "omniagent",
                "run-replay",
                "show",
                str(run.get("run_id", "运行ID")),
                "--runs",
                str(runs_dir),
                "--artifacts",
                str(artifacts_dir),
            ]
        )
        lines.append(f"  查看详情：{show_command}")
    return "\n".join(lines)


def _render_history_result_summary(run: dict[str, Any], status_label: str) -> str:
    summary = run.get("result_summary")
    if not isinstance(summary, str) or not summary:
        return status_label
    rendered = []
    for part in summary.split(", "):
        count, separator, state = part.partition(" ")
        label = _HISTORY_STATUS_LABELS.get(state)
        if separator and count.isdigit() and label:
            rendered.append(f"{count} 个{label}步骤")
        else:
            rendered.append(part)
    return "、".join(rendered)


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
