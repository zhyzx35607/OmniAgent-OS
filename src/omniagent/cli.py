"""Minimal command-line entry point."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from .eval import EvalArena, load_suite, render_markdown
from .eval.arena import compare_results
from .eval.replay import compare_runs as compare_replay_runs
from .eval.replay import evaluate_corpus, load_json
from .evaluation.scheduler import (
    EvaluationOutcome,
    ResourceBudget,
    compare_paired,
    load_cases,
    run_cases,
    run_record,
    write_jsonl,
)
from .router import LLMRouter, MockProvider
from .trace import EventLedger, OTLPExporter, Span, SpanContext

FORMAT_VERSION = 3


def _assignments(items: list[str], option: str) -> dict[str, str]:
    values = {}
    for item in items:
        if "=" not in item:
            raise SystemExit(f"{option} expects NAME=VALUE")
        name, value = item.split("=", 1)
        if not name or name in values:
            raise SystemExit(f"{option} names must be non-empty and unique")
        values[name] = value
    return values


def _workflow_preview_input(field: object, value: str) -> object:
    kind = field.kind
    if kind in {"json", "number", "select"}:
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            if kind != "select":
                raise ValueError(f"工作流输入 {field.name!r} 必须是有效的 JSON") from None
            parsed = value
        if kind == "select" and not any(
            type(parsed) is type(option.value) and parsed == option.value
            for option in field.options
        ) and any(
            isinstance(option.value, str) and value == option.value
            for option in field.options
        ):
            return value
        return parsed
    return value


def _workflow_preview_value(value: object, limit: int = 120) -> str:
    rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if len(rendered) > limit:
        return rendered[: limit - 1] + "…"
    return rendered


def _workflow_preview_command(args: argparse.Namespace) -> None:
    from .run_to_workflow import RunWorkflowDefinition
    from .workflow_input_forms import validate_workflow_input_values

    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", args.workflow_id):
        raise SystemExit("工作流 ID 只能包含字母、数字、下划线或连字符（长度为 1–128 个字符）")

    definitions = Path(args.data_dir).expanduser() / "run-workflows" / "definitions"
    definition_path = definitions / f"{args.workflow_id}.json"
    try:
        raw_definition = json.loads(definition_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"在 {definitions} 中找不到工作流 {args.workflow_id!r}") from None
    except (OSError, json.JSONDecodeError):
        raise SystemExit(f"无法读取工作流 {args.workflow_id!r} 的定义文件") from None
    try:
        definition = RunWorkflowDefinition.from_dict(raw_definition)
    except (KeyError, TypeError, ValueError):
        raise SystemExit(f"工作流定义无效：{definition_path}") from None

    supplied = {}
    for assignment in args.input:
        if "=" not in assignment:
            raise SystemExit("--input 参数格式应为 名称=值")
        name, value = assignment.split("=", 1)
        if not name or name in supplied:
            raise SystemExit("--input 中的名称不能为空且不能重复")
        supplied[name] = value
    fields_by_name = {field.name: field for field in definition.input_fields}
    unknown = set(supplied) - set(fields_by_name)
    if unknown:
        raise SystemExit(f"未知的工作流输入：{', '.join(sorted(unknown))}")

    missing_required = [
        field.name
        for field in definition.input_fields
        if field.required
        and (
            supplied.get(field.name, field.default) is None
            or (
                isinstance(supplied.get(field.name, field.default), str)
                and not supplied.get(field.name, field.default).strip()
            )
        )
    ]
    if missing_required:
        raise SystemExit(f"缺少必填工作流输入：{', '.join(missing_required)}")

    values_by_task = {}
    try:
        for name, value in supplied.items():
            field = fields_by_name[name]
            values_by_task[field.task_id] = _workflow_preview_input(field, value)
        values_by_task = validate_workflow_input_values(definition.input_fields, values_by_task)
        graph = definition.graph_with_values(values_by_task)
    except (TypeError, ValueError):
        raise SystemExit("工作流输入无效，请检查输入格式、类型、必填项及可选值") from None

    print(f"工作流：{definition.name}（{definition.id}）")
    if definition.description:
        print(f"说明：{definition.description}")
    print("输入：")
    for field in definition.input_fields:
        if field.task_id in values_by_task:
            value = _workflow_preview_value(values_by_task[field.task_id])
            source = "已提供" if field.name in supplied else "默认值"
        else:
            value = "（未设置）"
            source = "可选"
        print(f"  - {field.name}（{field.label}；{source}）：{value}")

    print("步骤（按依赖顺序）：")
    tasks_by_id = {task.task_id: task for task in graph.tasks}
    input_task_ids = {field.task_id for field in definition.input_fields}
    operation_labels = {
        "copy": "复制",
        "prefix": "添加前缀",
        "append": "添加后缀",
        "write_file": "写入文件",
    }
    type_labels = {"approval": "审批", "human_input": "人工输入"}
    state_labels = {"succeeded": "成功", "failed": "失败"}
    for index, task_id in enumerate(graph.topological_order(), start=1):
        task = tasks_by_id[task_id]
        details = []
        payload = task.payload
        step_type = payload.get("type")
        operation = payload.get("operation")
        if isinstance(step_type, str) and step_type:
            details.append(f"类型：{type_labels.get(step_type, step_type)}")
        if isinstance(operation, str) and operation:
            details.append(f"操作：{operation_labels.get(operation, operation)}")
        if task_id not in input_task_ids and "input" in payload:
            details.append(f"输入：{_workflow_preview_value(payload['input'])}")
        for key, label in (
            ("prefix", "前缀"),
            ("suffix", "后缀"),
            ("filename", "文件名"),
            ("prompt", "提示"),
        ):
            value = payload.get(key)
            if isinstance(value, str) and value:
                details.append(f"{label}：{_workflow_preview_value(value)}")
        if payload.get("default_from_previous") is True:
            details.append("默认沿用上一步输入")
        condition = payload.get("condition")
        if isinstance(condition, dict):
            condition_state = state_labels.get(condition.get("state"), condition.get("state"))
            details.append(f"条件：{condition.get('task')} 状态为 {condition_state}")
        if task.depends_on:
            details.append(f"依赖：{', '.join(task.depends_on)}")
        suffix = f"（{'；'.join(details)}）" if details else ""
        print(f"  {index}. {task_id}{suffix}")
    print("仅供预览；不会启动工作流，也不会创建运行记录。")


def _task_app_command(args: argparse.Namespace) -> None:
    from .task_apps import TaskApp, TaskAppStore

    store = TaskAppStore(args.store)
    if args.task_app_command == "create":
        events = EventLedger(args.trace).events(args.run_id)
        completion = next(
            (event for event in reversed(events) if event.kind == "run.completed"), None
        )
        if completion is not None and completion.payload.get("status") not in {
            "completed",
            "succeeded",
        }:
            raise SystemExit(f"source run {args.run_id!r} did not succeed")
        llm_event = next(
            (event for event in reversed(events) if event.kind == "llm.completed"), None
        )
        if llm_event is None or not isinstance(llm_event.payload.get("prompt"), str):
            raise SystemExit(f"successful source run {args.run_id!r} was not found in {args.trace}")
        if completion is None and not llm_event.payload.get("output"):
            raise SystemExit(f"source run {args.run_id!r} has no successful output")

        sources = _assignments(args.field, "--field")
        labels = _assignments(args.label, "--label")
        defaults = _assignments(args.default, "--default")
        if not sources:
            raise SystemExit("create needs at least one --field NAME=SOURCE")
        if unknown := (set(labels) | set(defaults)) - set(sources):
            raise SystemExit(
                f"labels/defaults reference unknown fields: {', '.join(sorted(unknown))}"
            )
        fields = [
            {
                "name": name,
                "source": source,
                "label": labels.get(name, name.replace("_", " ").title()),
                "default": defaults.get(name, source),
            }
            for name, source in sources.items()
        ]
        payload = llm_event.payload
        settings = payload.get("execution_settings", {})
        if not settings:
            settings = {key: payload[key] for key in ("provider", "model") if key in payload}
        app = TaskApp.from_run(
            name=args.name,
            run_id=args.run_id,
            request=payload["prompt"],
            fields=fields,
            execution_settings=settings,
            description=args.description,
        )
        store.save(app)
        print(
            json.dumps({"app": app.to_dict(), "preview": app.render({})}, indent=2, sort_keys=True)
        )
    elif args.task_app_command == "list":
        print(json.dumps([
            {
                "id": app.id,
                "name": app.name,
                "description": app.description,
                "fields": [field.to_dict() for field in app.fields],
                "run_count": len(store.run_history(app.id)),
            }
            for app in store.list()
        ], indent=2, sort_keys=True))
    elif args.task_app_command == "show":
        app = store.get(args.app_id)
        print(
            json.dumps(
                {"app": app.to_dict(), "history": store.run_history(app.id)},
                indent=2,
                sort_keys=True,
            )
        )
    elif args.task_app_command == "preview":
        app = store.get(args.app_id)
        print(app.render(_assignments(args.input, "--input")))
    elif args.task_app_command == "edit":
        app = store.get(args.app_id)
        definition = app.to_dict()
        labels = _assignments(args.label, "--label")
        defaults = _assignments(args.default, "--default")
        known = {field["name"] for field in definition["fields"]}
        if unknown := (set(labels) | set(defaults)) - known:
            raise SystemExit(f"unknown fields: {', '.join(sorted(unknown))}")
        for field in definition["fields"]:
            if field["name"] in labels:
                field["label"] = labels[field["name"]]
            if field["name"] in defaults:
                field["default"] = defaults[field["name"]]
        if args.description is not None:
            definition["description"] = args.description
        if args.template is not None:
            definition["request_template"] = args.template
        updated = store.save(TaskApp.from_dict(definition))
        print(json.dumps(updated.to_dict(), indent=2, sort_keys=True))
    elif args.task_app_command == "export":
        path = store.export_definition(args.app_id, args.file)
        print(json.dumps({"app_id": args.app_id, "file": str(path)}, sort_keys=True))
    elif args.task_app_command == "import":
        app = store.import_definition(args.file)
        print(json.dumps(app.to_dict(), indent=2, sort_keys=True))
    elif args.task_app_command == "history":
        print(json.dumps(store.run_history(args.app_id), indent=2, sort_keys=True))
    elif args.task_app_command == "run":
        from .submission import submit_request

        app = store.get(args.app_id)
        request = app.render(_assignments(args.input, "--input"))
        result = submit_request(
            request,
            trace_path=args.trace,
            scheduler_path=args.scheduler,
            artifacts_path=args.artifacts,
            settings=dict(app.execution_settings),
            app_id=app.id,
            policy_path=args.policy,
            approved=args.approve,
        )
        result.setdefault("artifacts", [])
        store.record_run(
            app.id,
            {
                "run_id": result["run_id"],
                "status": result.get("status", "unknown"),
                "request": request,
                "output": result.get("output", ""),
                "artifacts": result["artifacts"],
            },
        )
        print(json.dumps(result, indent=2, sort_keys=True))
    elif args.task_app_command == "open":
        from .artifact_store import ArtifactRef
        from .submission import open_artifact

        matches = [
            record for record in store.run_history(args.app_id) if record["run_id"] == args.run_id
        ]
        if not matches:
            raise SystemExit(f"run {args.run_id!r} was not found in task app history")
        artifacts = matches[-1].get("artifacts", [])
        if matches[-1].get("status") != "completed":
            raise SystemExit(f"run {args.run_id!r} has no completed output")
        refs = []
        for artifact in artifacts:
            raw = artifact.get("reference", artifact) if isinstance(artifact, dict) else artifact
            if isinstance(raw, dict) and "digest" in raw:
                refs.append(ArtifactRef.from_dict(raw))
        if not refs:
            output = matches[-1].get("output", "")
            if args.output:
                Path(args.output).write_text(output, encoding="utf-8")
            else:
                print(output)
            return
        selected = next((ref for ref in refs if ref.media_type.startswith("text/")), refs[0])
        content = open_artifact(
            selected.to_dict(), args.artifacts, authorized_runs=[args.run_id]
        )
        if args.output:
            Path(args.output).write_bytes(content)
        else:
            sys.stdout.buffer.write(content)
            if content and not content.endswith(b"\n"):
                sys.stdout.buffer.write(b"\n")


def _delivery_command(args: argparse.Namespace) -> int:
    from .delivery_bundles import create_delivery_bundle, list_delivery_artifacts
    from .folder_tasks.manager import FolderTaskManager

    try:
        manager = FolderTaskManager(args.data_dir)
        if args.delivery_action == "list":
            rows = list_delivery_artifacts(manager, args.run_id)
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            return 0

        note = args.note or ""
        if args.note_file:
            try:
                note = Path(args.note_file).expanduser().read_text(encoding="utf-8")
            except (OSError, UnicodeError) as error:
                raise SystemExit(f"无法读取交付说明文件：{error}") from error
        selected = {
            item["artifact_id"]: item
            for item in list_delivery_artifacts(manager, args.run_id)
        }
        unknown = [identity for identity in args.artifact_id if identity not in selected]
        if unknown:
            raise SystemExit(f"本次运行没有这些可交付成果：{', '.join(unknown)}")
        content = create_delivery_bundle(
            manager,
            args.run_id,
            args.artifact_id,
            package_name=args.package_name,
            note=note,
        )
        output = Path(args.output).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(content)
    except KeyError as error:
        if error.args and error.args[0] == args.run_id:
            message = f"未找到运行记录：{args.run_id}。请先使用 delivery list 查看可交付成果。"
        else:
            message = str(error)
        raise SystemExit(message) from error
    except OSError as error:
        raise SystemExit("无法写入交付包，请检查数据目录、说明文件和输出路径。") from error
    except ValueError as error:
        raise SystemExit(str(error)) from error
    print(
        json.dumps(
            {
                "运行编号": args.run_id,
                "交付包": str(output),
                "包名": args.package_name,
                "所选成果": [selected[identity]["path"] for identity in args.artifact_id],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _run_report_command(args: argparse.Namespace) -> None:
    from .run_replay.runner import run_timeline, show_run
    from .run_reports import render_handoff_report, render_run_report

    try:
        detail = show_run(args.run_id, runs=args.runs, artifacts=args.artifacts)
        if args.handoff:
            timeline = run_timeline(args.run_id, runs=args.runs)
            content = render_handoff_report(detail, timeline, artifacts_root=args.artifacts)
            report_format = "交接 Markdown"
            extension = "md"
        else:
            content = render_run_report(detail, args.format)
            report_format = args.format
            extension = "md" if args.format == "markdown" else "html"
        output = args.output or Path(f"omniagent-run-{args.run_id}.{extension}")
        output = output.expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(content, encoding="utf-8")
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise SystemExit(f"无法导出运行报告：{error}") from error

    print(
        json.dumps(
            {"运行编号": args.run_id, "格式": report_format, "报告文件": str(output)},
            ensure_ascii=False,
            indent=2,
        )
    )


def main() -> None:
    argv = sys.argv[1:]
    compare_argv = None
    if argv and argv[0] == "compare":
        compare_argv = argv[1:]
    elif len(argv) >= 3 and argv[0] == "--data-dir" and argv[2] == "compare":
        compare_argv = ["--data-dir", argv[1], *argv[3:]]
    if compare_argv is not None:
        from .result_compare.cli import main as compare_main

        raise SystemExit(compare_main(compare_argv))

    from .cli_help import ChineseArgumentParser

    parser = ChineseArgumentParser(
        prog="omniagent",
        description="OmniAgent OS 命令行工具。",
        add_help=False,
    )
    parser._positionals.title = "位置参数"
    parser._optionals.title = "选项"
    parser.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")
    sub = parser.add_subparsers(dest="command", required=True)
    from .run_controls.cli import add_run_control_parser

    add_run_control_parser(sub)
    from .run_replay.cli import add_run_replay_parser

    add_run_replay_parser(sub)
    next(action for action in sub._choices_actions if action.dest == "run-replay").help = (
        "重放或续跑已保存的工作流运行"
    )
    report = sub.add_parser(
        "run-report",
        help="导出已保存工作流运行的 Markdown 或 HTML 报告",
        description="将一次已保存的工作流运行导出为可分享的 Markdown 或 HTML 报告。",
    )
    report._positionals.title = "位置参数"
    report._optionals.title = "选项"
    report.add_argument("run_id", metavar="运行编号", help="已保存运行的 ID")
    report.add_argument(
        "--format",
        choices=("markdown", "html"),
        default="markdown",
        help="报告格式，默认为 Markdown",
    )
    report.add_argument(
        "--handoff",
        action="store_true",
        help="导出包含实际结果、时间线和文件产物的交接 Markdown 报告",
    )
    report.add_argument("--output", type=Path, metavar="文件路径", help="报告保存路径")
    report.add_argument(
        "--runs", type=Path, default=Path("omniagent-runs"), metavar="目录", help="运行记录目录"
    )
    report.add_argument(
        "--artifacts",
        type=Path,
        default=Path("omniagent-artifacts"),
        metavar="目录",
        help="产物目录",
    )
    run = sub.add_parser("run")
    run.add_argument("prompt")
    run.add_argument("--trace", default="omniagent.sqlite")
    folder_tasks = sub.add_parser(
        "folder-tasks", help="运行或启动文件任务工作流", add_help=False
    )
    folder_tasks._positionals.title = "位置参数"
    folder_tasks._optionals.title = "选项"
    folder_tasks.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")
    folder_tasks.add_argument(
        "args",
        nargs=argparse.REMAINDER,
        metavar="子命令及其参数",
        help="文件任务子命令及其参数",
    )
    file_tasks = sub.add_parser("file-tasks", help="启动带本地附件的代理任务")
    file_tasks.add_argument("args", nargs=argparse.REMAINDER)
    delivery = sub.add_parser(
        "delivery",
        help="选择本次运行的成果并制作交付包",
        description=(
            "从运行登记中列出成果并导出 ZIP 交付包。运行成功或失败都可导出已登记且仍可读取的成果；"
            "交付包包含运行摘要、所选文件、中文交付说明和文件清单。"
        ),
        add_help=False,
    )
    delivery._positionals.title = "位置参数"
    delivery._optionals.title = "选项"
    delivery.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")
    delivery_actions = delivery.add_subparsers(dest="delivery_action", required=True)
    delivery_list = delivery_actions.add_parser(
        "list",
        help="列出本次运行已登记的成果",
        description=(
            "列出指定运行中已登记且仍可读取的成果文件。即使运行失败，"
            "此前已生成并登记的成果仍可供导出。"
        ),
        add_help=False,
    )
    delivery_list._positionals.title = "位置参数"
    delivery_list._optionals.title = "选项"
    delivery_list.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")
    delivery_list.add_argument("run_id", metavar="运行编号", help="要查询的运行编号")
    delivery_list.add_argument(
        "--data-dir", default=".folder_tasks", metavar="数据目录", help="文件任务工作区目录"
    )
    delivery_export = delivery_actions.add_parser(
        "export",
        help="导出所选成果和运行摘要为 ZIP 交付包",
        description=(
            "按成果编号打包所选文件，并附上运行摘要、中文交付说明和文件清单。"
            "运行失败时，也可导出此前已登记且仍可读取的成果。"
        ),
        add_help=False,
    )
    delivery_export._positionals.title = "位置参数"
    delivery_export._optionals.title = "选项"
    delivery_export.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")
    delivery_export.add_argument("run_id", metavar="运行编号", help="要导出的运行编号")
    delivery_export.add_argument("output", metavar="ZIP路径", help="ZIP 文件保存路径")
    delivery_export.add_argument(
        "--artifact-id",
        action="append",
        required=True,
        metavar="成果编号",
        help="要交付的成果编号，可重复指定；先用 delivery list 查询",
    )
    delivery_export.add_argument(
        "--package-name", default="任务成果包", metavar="包名", help="包内说明所用的交付包名称"
    )
    delivery_note = delivery_export.add_mutually_exclusive_group()
    delivery_note.add_argument(
        "--note", metavar="说明", help="填写简体中文交付说明，写入交付说明.md"
    )
    delivery_note.add_argument(
        "--note-file", metavar="说明文件", help="从 UTF-8 文本文件读取交付说明"
    )
    delivery_export.add_argument(
        "--data-dir", default=".folder_tasks", metavar="数据目录", help="文件任务工作区目录"
    )
    batch = sub.add_parser("batch", help="预览 CSV、映射工作流输入并批量启动任务")
    batch.add_argument("args", nargs=argparse.REMAINDER, help="批次子命令及其参数")
    table_runs = sub.add_parser(
        "table-runs",
        help="启动 CSV 表格工作流运行界面",
        description="上传 CSV、映射已有工作流输入，并逐行运行表格记录。",
    )
    table_runs_sub = table_runs.add_subparsers(dest="table_runs_command", required=True)
    table_web = table_runs_sub.add_parser("web", help="启动本地表格运行界面")
    table_web.add_argument("--host", default="127.0.0.1", help="本地监听地址")
    table_web.add_argument("--port", default=8765, type=int, help="本地监听端口")
    table_web.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
    table_web.add_argument("--policy", help="工作流执行策略文件")
    compare = sub.add_parser("compare", help="比较两个已完成并保存的运行")
    compare.add_argument("args", nargs=argparse.REMAINDER)
    run.add_argument("--scheduler", default="scheduler.jsonl")
    run.add_argument("--artifacts", default="omniagent-artifacts")
    run.add_argument("--provider")
    run.add_argument("--model")
    run.add_argument("--offline", action="store_true", help="use the deterministic mock provider")
    task_apps = sub.add_parser("task-app", help="保存并运行可重复使用的任务表单")
    task_apps_sub = task_apps.add_subparsers(dest="task_app_command", required=True)

    def app_store(command: argparse.ArgumentParser) -> None:
        command.add_argument(
            "--store", default=str(Path.home() / ".local/share/omniagent/task-apps")
        )

    create_app = task_apps_sub.add_parser("create", help="make an app from a successful run")
    create_app.add_argument("name")
    create_app.add_argument("--run-id", required=True)
    create_app.add_argument("--trace", default="omniagent.sqlite")
    create_app.add_argument("--field", action="append", default=[], metavar="NAME=SOURCE")
    create_app.add_argument("--label", action="append", default=[], metavar="NAME=LABEL")
    create_app.add_argument("--default", action="append", default=[], metavar="NAME=VALUE")
    create_app.add_argument("--description", default="")
    app_store(create_app)

    list_apps = task_apps_sub.add_parser("list", help="show saved task apps")
    app_store(list_apps)
    show_app = task_apps_sub.add_parser("show", help="show an app and its run history")
    show_app.add_argument("app_id")
    app_store(show_app)
    preview_app = task_apps_sub.add_parser("preview", help="preview a rendered task request")
    preview_app.add_argument("app_id")
    preview_app.add_argument("--input", action="append", default=[], metavar="NAME=VALUE")
    app_store(preview_app)
    edit_app = task_apps_sub.add_parser("edit", help="edit field labels, defaults, or template")
    edit_app.add_argument("app_id")
    edit_app.add_argument("--label", action="append", default=[], metavar="NAME=LABEL")
    edit_app.add_argument("--default", action="append", default=[], metavar="NAME=VALUE")
    edit_app.add_argument("--description")
    edit_app.add_argument("--template")
    app_store(edit_app)
    export_app = task_apps_sub.add_parser("export", help="export an editable definition")
    export_app.add_argument("app_id")
    export_app.add_argument("file")
    app_store(export_app)
    import_app = task_apps_sub.add_parser("import", help="import an editable definition")
    import_app.add_argument("file")
    app_store(import_app)
    history_app = task_apps_sub.add_parser("history", help="show an app's runs and artifacts")
    history_app.add_argument("app_id")
    app_store(history_app)
    run_app = task_apps_sub.add_parser("run", help="fill out the form and submit fresh work")
    run_app.add_argument("app_id")
    run_app.add_argument("--input", action="append", default=[], metavar="NAME=VALUE")
    run_app.add_argument("--trace", default="omniagent.sqlite")
    run_app.add_argument("--scheduler", default="scheduler.jsonl")
    run_app.add_argument("--artifacts", default="omniagent-artifacts")
    run_app.add_argument("--policy", help="capability policy document")
    run_app.add_argument("--approve", action="store_true", help="approve a policy-gated submission")
    app_store(run_app)
    open_app = task_apps_sub.add_parser("open", help="open a run's output artifact")
    open_app.add_argument("app_id")
    open_app.add_argument("--run-id", required=True)
    open_app.add_argument("--artifacts", default="omniagent-artifacts")
    open_app.add_argument("--output", help="write bytes to a file instead of stdout")
    app_store(open_app)
    workflow_preview = sub.add_parser(
        "workflow-preview",
        help="预览已保存的工作流及解析后的输入值，不会执行工作流",
    )
    workflow_preview.add_argument("workflow_id", metavar="工作流ID", help="已保存工作流的 ID")
    workflow_preview.add_argument(
        "--input",
        action="append",
        default=[],
        metavar="名称=值",
        help="设置工作流输入值，可重复指定",
    )
    workflow_preview.add_argument(
        "--data-dir",
        default=".folder_tasks",
        metavar="目录",
        help="包含已保存工作流定义的工作区数据目录",
    )
    from .task_recipes.cli import add_recipe_parser

    add_recipe_parser(sub)
    next(action for action in sub._choices_actions if action.dest == "recipe").help = (
        "预览并运行可重复使用的任务配方"
    )
    workflow_schedules = sub.add_parser(
        "workflow-schedules", help="创建、查看和管理工作流定时任务"
    )
    workflow_schedules.add_argument(
        "args", nargs=argparse.REMAINDER, help="定时任务子命令及其参数"
    )
    trace = sub.add_parser("trace")
    trace.add_argument("run_id", nargs="?")
    trace.add_argument("--store", default="omniagent.sqlite")
    trace.add_argument("--validate", dest="trace_action", action="store_const", const="validate")
    trace.add_argument("--summarize", dest="trace_action", action="store_const", const="summarize")
    trace.add_argument("--file", dest="trace_file")
    trace_merge = sub.add_parser("trace-merge")
    trace_merge.add_argument("segments", nargs="+", help="segment JSONL input files")
    trace_merge.add_argument("--output", required=True, help="canonical event JSONL output")
    trace_merge.add_argument("--diagnostics", required=True, help="causality findings JSON output")
    trace_merge.add_argument("--late-window", type=int, default=2)
    export = sub.add_parser("export")
    export.add_argument("run_id")
    export.add_argument("--store", default="omniagent.sqlite")
    export.add_argument("--endpoint", required=True)
    export.add_argument("--batch-size", type=int, default=64)
    export.add_argument("--queue-size", type=int, default=1024)
    export.add_argument("--sensitive-field", action="append", default=[])
    replay = sub.add_parser("replay")
    replay.add_argument("run_id")
    replay.add_argument("--store", default="omniagent.sqlite")
    dag_replay = sub.add_parser("dag-replay")
    dag_replay.add_argument("events", help="JSONL file containing a graph and task events")
    scheduler = sub.add_parser("scheduler")
    scheduler_sub = scheduler.add_subparsers(dest="scheduler_command", required=True)
    scheduler_simulate = scheduler_sub.add_parser("simulate")
    scheduler_simulate.add_argument("--spec", required=True)
    scheduler_simulate.add_argument("--output")
    runtime_budget = sub.add_parser("runtime-budget")
    runtime_budget.add_argument("scenario", help="deterministic run-budget scenario JSON")
    run_state = sub.add_parser("run-state")
    run_state.add_argument("events", help="versioned event JSONL")
    run_state.add_argument("--snapshot", help="load or write a projection snapshot")
    run_state.add_argument("--task", help="return one task projection")
    contracts = sub.add_parser("tool-contracts", help="比较各提供方的工具契约")
    contracts.add_argument("--consumer", required=True, help="consumer contract JSON")
    contracts.add_argument("--providers", required=True, help="JSON array of provider contracts")
    evaluate = sub.add_parser("eval")
    eval_sub = evaluate.add_subparsers(dest="eval_command", required=True)
    eval_run = eval_sub.add_parser("run")
    eval_run.add_argument("--suite", required=True)
    eval_run.add_argument("--baseline")
    eval_run.add_argument("--format", choices=("markdown", "json"), default="markdown")
    eval_run.add_argument("--pass-k", type=int, default=1)
    eval_run.add_argument("--output")
    eval_corpus = eval_sub.add_parser("corpus")
    eval_corpus.add_argument("--cases", required=True)
    eval_corpus.add_argument("--traces", required=True)
    eval_corpus.add_argument("--output")
    eval_compare = eval_sub.add_parser("compare")
    eval_compare.add_argument("--current", required=True)
    eval_compare.add_argument("--baseline", required=True)
    eval_compare.add_argument("--threshold", action="append", default=[], metavar="METRIC=VALUE")
    eval_compare.add_argument("--output")
    eval_report = eval_sub.add_parser("report")
    eval_report.add_argument("--comparison", required=True)
    eval_trace = sub.add_parser("eval-trace")
    eval_trace.add_argument("events", help="scenario and trace JSONL records")
    eval_trace.add_argument("--output", help="report JSONL (default: stdout)")
    eval_schedule = eval_sub.add_parser("schedule")
    eval_schedule.add_argument("--cases", required=True)
    eval_schedule.add_argument("--variant", default="candidate")
    eval_schedule.add_argument("--run-id", default="run")
    eval_schedule.add_argument("--max-tokens", required=True, type=int)
    eval_schedule.add_argument("--max-time-ms", default=2_147_483_647, type=int)
    eval_schedule.add_argument("--concurrency", default=1, type=int)
    eval_schedule.add_argument("--baseline")
    eval_schedule.add_argument("--output")
    eval_schedule.add_argument("--jsonl-output")
    distributed = sub.add_parser("distributed")
    distributed_sub = distributed.add_subparsers(dest="distributed_command", required=True)
    demo = distributed_sub.add_parser("demo")
    demo.add_argument("--store")
    demo.add_argument("--seed", type=int, default=0)
    lease_replay = distributed_sub.add_parser("replay")
    lease_replay.add_argument("events", nargs="?", help="versioned worker-event JSONL file")
    lease_replay.add_argument(
        "--input", dest="events_option", help="versioned worker-event JSONL file"
    )
    lease_replay.add_argument("--store", help="replay the coordinator SQLite event log")
    lease = sub.add_parser("lease-scheduler")
    lease.add_argument("action", choices=("submit", "poll", "renew", "complete", "inspect"))
    lease.add_argument("--store", default="scheduler.jsonl")
    lease.add_argument("--task")
    lease.add_argument("--worker")
    lease.add_argument("--fence", type=int)
    lease.add_argument("--payload", default="{}")
    lease.add_argument("--result", default="null")
    execution = sub.add_parser("execution")
    execution_sub = execution.add_subparsers(dest="execution_command", required=True)
    execution_sub.add_parser("replay")
    journal = sub.add_parser("tool-journal")
    journal.add_argument("journal_file")
    journal.add_argument(
        "action", choices=("inspect", "recover", "replay"), default="inspect", nargs="?"
    )
    orchestration = sub.add_parser("orchestration")
    orchestration_sub = orchestration.add_subparsers(dest="orchestration_command", required=True)
    orchestration_run = orchestration_sub.add_parser("run")
    orchestration_run.add_argument("--plan", required=True)
    orchestration_run.add_argument("--store", required=True)
    approval_inbox = sub.add_parser("approval-inbox", help="审查代理提出的操作")
    approval_inbox_sub = approval_inbox.add_subparsers(
        dest="approval_inbox_action", required=True
    )
    approval_demo = approval_inbox_sub.add_parser(
        "demo", help="run the synthetic approval and resume workflow"
    )
    approval_demo.add_argument("--store", default="approval-inbox.sqlite")
    approval_smoke = approval_inbox_sub.add_parser(
        "smoke", help="run and verify the complete approval inbox workflow"
    )
    approval_smoke.add_argument("--store", default="approval-inbox.sqlite")
    for action in ("list", "show", "approve", "reject", "request-changes"):
        command = approval_inbox_sub.add_parser(action)
        command.add_argument("--store", default="approval-inbox.sqlite")
        if action == "list":
            command.add_argument("--all", action="store_true")
        if action != "list":
            command.add_argument("item_id")
        if action in {"reject", "request-changes"}:
            command.add_argument("--note", default="")
    checkpoint = sub.add_parser("checkpoint")
    checkpoint_sub = checkpoint.add_subparsers(dest="checkpoint_command", required=True)
    checkpoint_create = checkpoint_sub.add_parser("create")
    checkpoint_create.add_argument("--store", required=True)
    checkpoint_create.add_argument("--plan")
    checkpoint_inspect = checkpoint_sub.add_parser("inspect")
    checkpoint_inspect.add_argument("digest")
    checkpoint_inspect.add_argument("--store", required=True)
    checkpoint_validate = checkpoint_sub.add_parser("validate")
    checkpoint_validate.add_argument("input", help="checkpoint JSON file, bounded to 4 MiB")
    checkpoint_recover = checkpoint_sub.add_parser("recover")
    checkpoint_recover.add_argument("digest")
    checkpoint_recover.add_argument("--store", required=True)
    checkpoint_recover.add_argument("--plan", required=True)
    checkpoint_recover.add_argument("--events", required=True, help="SQLite event ledger")
    checkpoint_recover.add_argument(
        "--artifacts", help="JSON file containing available artifact references"
    )
    artifact = sub.add_parser("artifact")
    artifact_sub = artifact.add_subparsers(dest="artifact_command", required=True)
    artifact_lookup = artifact_sub.add_parser("lookup")
    artifact_lookup.add_argument("--store", required=True)
    artifact_lookup.add_argument("--input", required=True, help="JSON file with tool inputs")
    artifact_lookup.add_argument("--tool", required=True)
    artifact_lookup.add_argument("--tool-version", required=True)
    artifact_lookup.add_argument("--policy", required=True, help="JSON file with effective policy")
    artifact_lookup.add_argument(
        "--context", required=True, help="JSON file with execution-context constraints"
    )
    artifact_lineage = artifact_sub.add_parser("lineage")
    artifact_lineage.add_argument("key")
    artifact_lineage.add_argument("--store", default="artifacts.sqlite")
    artifact_lineage.add_argument(
        "--direction", choices=("ancestors", "descendants"), default="ancestors"
    )
    artifact_lineage.add_argument("--max-depth", type=int, default=32)
    artifact_plan = artifact_sub.add_parser("invalidate-plan")
    artifact_plan.add_argument("keys", nargs="+")
    artifact_plan.add_argument("--store", default="artifacts.sqlite")
    artifact_plan.add_argument("--max-depth", type=int, default=32)
    memory = sub.add_parser("memory")
    memory_sub = memory.add_subparsers(dest="memory_command", required=True)
    memory_import = memory_sub.add_parser("import")
    memory_import.add_argument("file")
    memory_import.add_argument("--store", default="memory.sqlite")
    memory_query = memory_sub.add_parser("query")
    memory_query.add_argument("subject")
    memory_query.add_argument("--predicate")
    memory_query.add_argument("--as-of")
    memory_query.add_argument("--observed-as-of")
    memory_query.add_argument("--store", default="memory.sqlite")
    memory_history = memory_sub.add_parser("history")
    memory_history.add_argument("subject")
    memory_history.add_argument("--predicate")
    memory_history.add_argument("--store", default="memory.sqlite")
    knowledge = sub.add_parser("knowledge")
    knowledge_sub = knowledge.add_subparsers(dest="knowledge_command", required=True)
    knowledge_ingest = knowledge_sub.add_parser("ingest")
    knowledge_ingest.add_argument("run_id")
    knowledge_ingest.add_argument("--trace-store", required=True)
    knowledge_ingest.add_argument("--store", default="evidence.sqlite")
    knowledge_report = knowledge_sub.add_parser("report")
    knowledge_report.add_argument("--store", default="evidence.sqlite")
    knowledge_report.add_argument("--output")
    for report_name in ("claims", "contradictions"):
        knowledge_report = knowledge_sub.add_parser(report_name)
        knowledge_report.add_argument("--store", default="evidence.sqlite")
        knowledge_report.add_argument("--output")
    knowledge_explain = knowledge_sub.add_parser("explain")
    knowledge_explain.add_argument("claim_id")
    knowledge_explain.add_argument("--max-hops", type=int, default=2)
    knowledge_explain.add_argument("--store", default="evidence.sqlite")
    policy = sub.add_parser("policy")
    policy_sub = policy.add_subparsers(dest="policy_command", required=True)
    policy_validate = policy_sub.add_parser("validate")
    policy_validate.add_argument("file")
    policy_explain = policy_sub.add_parser("explain")
    policy_explain.add_argument("file")
    policy_explain.add_argument("tool")
    policy_explain.add_argument("--capability", action="append", default=[])
    policy_explain.add_argument("--run-id", default="cli")
    policy_replay = sub.add_parser("policy-replay")
    policy_replay.add_argument("ledger", help="decision ledger JSONL")
    policy_replay.add_argument("--policy", required=True, help="versioned policy snapshot JSON")
    policy_replay.add_argument("--baseline", help="baseline snapshot for revision comparison")
    policy_replay.add_argument("--output", help="report output path, defaults to stdout")
    sandbox = sub.add_parser("sandbox")
    sandbox_sub = sandbox.add_subparsers(dest="sandbox_command", required=True)
    sandbox_demo = sandbox_sub.add_parser("demo")
    sandbox_demo.add_argument("--workspace", default=".")
    sandbox_demo.add_argument("--backend", choices=("local",), default="local")
    sandbox_jsonl = sandbox_sub.add_parser("jsonl")
    sandbox_jsonl.add_argument("--policy", required=True)
    sandbox_jsonl.add_argument("--input", default="-")
    broker_cli = sub.add_parser("sandbox-broker")
    broker_cli.add_argument("demo", choices=("demo",))
    broker_cli.add_argument("--workspace")
    sandbox_policy = sub.add_parser("sandbox-policy")
    sandbox_policy_sub = sandbox_policy.add_subparsers(dest="sandbox_policy_command", required=True)
    for action in ("validate", "compile"):
        command = sandbox_policy_sub.add_parser(action)
        command.add_argument("file")
    policy_evaluate = sandbox_policy_sub.add_parser("evaluate")
    policy_evaluate.add_argument("file")
    policy_evaluate.add_argument("request", help="JSON request file or - for stdin")
    args = parser.parse_args()
    if args.command == "folder-tasks":
        from .folder_tasks.cli import main as folder_tasks_main

        raise SystemExit(folder_tasks_main(args.args))
    elif args.command == "运行控制":
        raise SystemExit(args.func(args))
    elif args.command == "delivery":
        raise SystemExit(_delivery_command(args))
    elif args.command == "run-report":
        _run_report_command(args)
    elif args.command == "batch":
        from .batch_jobs.cli import main as batch_jobs_main

        raise SystemExit(batch_jobs_main(args.args))
    elif args.command == "table-runs":
        from .table_runs_ui.cli import main as table_runs_main

        forwarded = [
            "web",
            "--host",
            args.host,
            "--port",
            str(args.port),
            "--data-dir",
            args.data_dir,
        ]
        if args.policy:
            forwarded.extend(["--policy", args.policy])
        raise SystemExit(table_runs_main(forwarded))
    elif args.command == "file-tasks":
        from .file_tasks.cli import main as file_tasks_main

        raise SystemExit(file_tasks_main(args.args))
    elif args.command == "task-app":
        _task_app_command(args)
    elif args.command == "workflow-preview":
        _workflow_preview_command(args)
    elif args.command == "recipe":
        from .task_recipes.cli import run_recipe_command

        raise SystemExit(run_recipe_command(args))
    elif args.command == "workflow-schedules":
        from .workflow_schedules.cli import main as workflow_schedules_main

        raise SystemExit(workflow_schedules_main(args.args))
    elif args.command == "tool-contracts":
        from .tool_contracts import Contract, negotiate

        consumer = Contract.from_dict(json.loads(Path(args.consumer).read_text(encoding="utf-8")))
        providers = [
            Contract.from_dict(item)
            for item in json.loads(Path(args.providers).read_text(encoding="utf-8"))
        ]
        print(negotiate(providers, consumer).to_json())
    elif args.command == "runtime-budget":
        from .runtime_budget.scenario import run_scenario_file

        print(run_scenario_file(args.scenario), end="")
    elif args.command == "run-state":
        from .run_state import Projection, load_jsonl

        projection = Projection()
        diagnostics = []
        if args.snapshot and Path(args.snapshot).exists():
            try:
                projection = Projection.from_snapshot(
                    json.loads(Path(args.snapshot).read_text(encoding="utf-8"))
                )
            except (OSError, json.JSONDecodeError, TypeError, ValueError) as error:
                diagnostics.append({"code": "INVALID_SNAPSHOT", "detail": str(error)})
        events, parse_diagnostics = load_jsonl(args.events)
        diagnostics.extend(parse_diagnostics)
        for event in events:
            projection.apply(event)
        diagnostics.extend(projection.diagnostics)
        state = projection.state.to_dict() if projection.state else None
        if args.task:
            task = state["tasks"].get(args.task) if state else None
            result = {"task": task, "diagnostics": diagnostics}
        else:
            result = {"state": state, "diagnostics": diagnostics}
        if args.snapshot and state is not None:
            Path(args.snapshot).write_text(
                json.dumps(projection.snapshot(), sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        if diagnostics:
            raise SystemExit(1)
    elif args.command == "artifact" and args.artifact_command == "lookup":
        from .artifacts import ArtifactCache, artifact_key

        def read_json_file(filename: str) -> object:
            return json.loads(Path(filename).read_text(encoding="utf-8"))

        key = artifact_key(
            read_json_file(args.input),
            tool_name=args.tool,
            tool_version=args.tool_version,
            policy=read_json_file(args.policy),
        )
        decision = ArtifactCache(args.store).lookup(key, context=read_json_file(args.context))
        output = {
            "event": "cache_hit" if decision.reusable else decision.reason,
            "key": key.digest,
            "provenance": decision.record.provenance if decision.record else None,
            "value": decision.record.value if decision.record else None,
        }
        print(json.dumps(output, sort_keys=True))
    elif args.command == "artifact":
        from .artifacts import LineageIndex

        index = LineageIndex(args.store)
        if args.artifact_command == "lineage":
            print(
                json.dumps(
                    index.traverse(args.key, direction=args.direction, max_depth=args.max_depth),
                    sort_keys=True,
                )
            )
        else:
            print(
                json.dumps(
                    index.plan_invalidation(args.keys, max_depth=args.max_depth), sort_keys=True
                )
            )
    elif args.command == "eval-trace":
        from .evaluation.harness import canonical_jsonl, evaluate_jsonl, read_jsonl

        reports = evaluate_jsonl(read_jsonl(args.events))
        rendered = canonical_jsonl(reports)
        if args.output:
            Path(args.output).write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
    elif args.command == "lease-scheduler":
        from .distributed_execution import EventLog, Scheduler

        scheduler = Scheduler(EventLog(args.store))
        if args.action == "submit":
            print(scheduler.submit(args.task, json.loads(args.payload)).encode())
        elif args.action == "poll":
            lease_record = scheduler.poll(args.worker)
            print(lease_record.encode() if lease_record else "null")
        elif args.action == "renew":
            renewed = scheduler.renew(args.task, args.worker, args.fence)
            print(renewed.encode() if renewed else "null")
        elif args.action == "complete":
            print(
                json.dumps(
                    {
                        "completed": scheduler.complete(
                            args.task, args.worker, args.fence, json.loads(args.result)
                        )
                    }
                )
            )
        else:
            print(json.dumps(scheduler.state, sort_keys=True, indent=2))

    elif args.command == "dag-replay":
        from .dag_execution.replay import replay_jsonl

        print(json.dumps(replay_jsonl(args.events), indent=2, sort_keys=True))
    elif args.command == "scheduler":
        from .scheduler import simulate_file

        rendered = simulate_file(args.spec).canonical_json()
        if args.output:
            Path(args.output).write_text(rendered, encoding="utf-8")
        else:
            print(rendered, end="")
    elif args.command == "sandbox-broker":
        from .sandbox_broker.demo import run_demo

        print(run_demo(args.workspace), end="")
    elif args.command == "trace-merge":
        from .distributed_tracing import load_segments, merge_segments

        segments, input_diagnostics = load_segments(args.segments)
        result = merge_segments(segments, late_window=args.late_window)
        diagnostics = sorted(
            [*result.diagnostics, *input_diagnostics],
            key=lambda item: (item["code"], json.dumps(item, sort_keys=True)),
        )
        Path(args.output).write_text(result.canonical_jsonl(), encoding="utf-8")
        Path(args.diagnostics).write_text(
            json.dumps(
                {"run_id": result.run_id, "diagnostics": diagnostics}, sort_keys=True, indent=2
            )
            + "\n",
            encoding="utf-8",
        )
        if input_diagnostics:
            raise SystemExit(1)
    elif args.command == "sandbox":
        if args.sandbox_command == "jsonl":
            import threading

            from .sandbox import (
                ExecutionRequest,
                FilesystemGrant,
                LocalExecutionBackend,
                SandboxPolicy,
            )

            policy = SandboxPolicy.from_dict(json.loads(Path(args.policy).read_text()))
            source = sys.stdin if args.input == "-" else Path(args.input).open()
            backend = LocalExecutionBackend()
            try:
                for line_number, line in enumerate(source, 1):
                    if not line.strip():
                        continue
                    try:
                        item = json.loads(line)
                        request = ExecutionRequest(
                            tuple(item["command"]),
                            item["workspace"],
                            tuple(tuple(pair) for pair in item.get("environment", [])),
                            tuple(FilesystemGrant(**grant) for grant in item.get("paths", [])),
                            str(item.get("run_id", f"jsonl-{line_number}")),
                        )
                        cancellation = None
                        if "cancel_after_seconds" in item:
                            delay = float(item["cancel_after_seconds"])
                            if delay < 0:
                                raise ValueError("cancel_after_seconds must be nonnegative")
                            cancellation = threading.Event()
                            timer = threading.Timer(delay, cancellation.set)
                            timer.start()
                        else:
                            timer = None
                        try:
                            result = backend.execute(
                                request, policy, cancellation=cancellation
                            ).to_dict()
                        finally:
                            if timer:
                                timer.cancel()
                    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                        result = {
                            "run_id": f"jsonl-{line_number}",
                            "status": "invalid_request",
                            "reason": str(exc),
                        }
                    print(json.dumps(result, sort_keys=True), flush=True)
            finally:
                if source is not sys.stdin:
                    source.close()
            return
        import tempfile

        from .sandbox import ExecutionRequest, FilesystemGrant, LocalExecutionBackend, SandboxPolicy

        with tempfile.TemporaryDirectory(prefix="omniagent-sandbox-") as temporary:
            workspace = Path(temporary) / "workspace"
            workspace.mkdir()
            policy = SandboxPolicy(
                allowed_paths=(FilesystemGrant(str(workspace), read=True, write=True),),
                environment=("PATH", "LANG"),
                allow_subprocess=True,
                wall_clock_seconds=1.0,
                output_bytes=256,
            )
            backend = LocalExecutionBackend()
            cases = [
                ("allowed", [sys.executable, "-c", "print('sandbox-ok')"], (), ()),
                (
                    "traversal",
                    [sys.executable, "-c", "pass"],
                    (FilesystemGrant(str(workspace.parent), read=True),),
                    (),
                ),
                (
                    "environment_denied",
                    [sys.executable, "-c", "pass"],
                    (),
                    (("HOME", "/nonexistent"),),
                ),
                ("timeout", [sys.executable, "-c", "import time; time.sleep(10)"], (), ()),
                ("output_overflow", [sys.executable, "-c", "print('x' * 1024)"], (), ()),
            ]
            for label, command, paths, environment in cases:
                request = ExecutionRequest(
                    tuple(command), str(workspace), environment, paths, f"demo-{label}"
                )
                record = backend.execute(request, policy).to_dict()
                record["scenario"] = label
                print(json.dumps(record, sort_keys=True))
    elif args.command == "sandbox-policy":
        from .sandbox_policy import Policy, PolicyError, compile_policy, evaluate

        try:
            loaded = Policy.load(args.file)
            if args.sandbox_policy_command == "validate":
                result = {"valid": True, "version": loaded.version, "rules": len(loaded.rules)}
            elif args.sandbox_policy_command == "compile":
                result = compile_policy(loaded)
            else:
                source = sys.stdin if args.request == "-" else Path(args.request).open()
                try:
                    request = json.load(source)
                finally:
                    if source is not sys.stdin:
                        source.close()
                decision = evaluate(loaded, request)
                result = decision.to_dict()
            print(json.dumps(result, sort_keys=True, indent=2))
            if args.sandbox_policy_command == "evaluate" and not result["allowed"]:
                raise SystemExit(1)
        except (PolicyError, json.JSONDecodeError, OSError) as exc:
            print(json.dumps({"valid": False, "error": str(exc)}, sort_keys=True))
            raise SystemExit(2) from exc
    elif args.command == "policy":
        from .policy import Policy, evaluate

        loaded = Policy.load(args.file)
        if args.policy_command == "validate":
            print(json.dumps({"valid": True, "rules": len(loaded.rules)}, sort_keys=True))
        else:
            result = evaluate(
                loaded, tool=args.tool, capabilities=set(args.capability), run_id=args.run_id
            )
            print(json.dumps(result.to_dict(), sort_keys=True))
            if not result.allowed:
                raise SystemExit(1)
    elif args.command == "policy-replay":
        from .policy_replay import PolicySnapshot
        from .policy_replay import load_records_jsonl as load_policy_ledger
        from .policy_replay import replay as replay_policy
        from .policy_replay import replay_diff as diff_policy_replay
        from .policy_replay import stable_json as stable_policy_json

        records = load_policy_ledger(args.ledger)
        candidate = PolicySnapshot.load(args.policy)
        report = (
            diff_policy_replay(records, PolicySnapshot.load(args.baseline), candidate)
            if args.baseline
            else replay_policy(records, candidate)
        )
        serialized = stable_policy_json(report)
        if args.output:
            Path(args.output).write_text(serialized, encoding="utf-8")
        else:
            print(serialized, end="")
    elif args.command == "run":
        from .submission import submit_request

        settings = {
            key: value for key, value in {"provider": args.provider, "model": args.model}.items()
            if value is not None
        }
        result = submit_request(
            args.prompt,
            trace_path=args.trace,
            scheduler_path=args.scheduler,
            artifacts_path=args.artifacts,
            settings=settings,
            offline=args.offline,
        )
        print(json.dumps(result, sort_keys=True))
    elif args.command == "run-replay":
        from .run_replay.cli import run_command

        run_command(args)
    elif args.command == "trace":
        if args.trace_action in {"validate", "summarize"}:
            from .tracing import load_jsonl, summarize, validate_records

            if not args.trace_file:
                raise SystemExit("trace validation and summary require --file")
            records, parse_diagnostics = load_jsonl(args.trace_file)
            diagnostics = validate_records(records, parse_diagnostics)
            if args.trace_action == "validate":
                validation = {
                    "valid": not diagnostics,
                    "record_count": len(records),
                    "diagnostics": diagnostics,
                }
                print(json.dumps(validation, indent=2, sort_keys=True), flush=True)
            else:
                report = summarize(records)
                report["diagnostics"] = diagnostics
                print(json.dumps(report, indent=2, sort_keys=True), flush=True)
            if diagnostics:
                raise SystemExit(1)
            return
        print(
            json.dumps(
                [event.__dict__ for event in EventLedger(args.store).events(args.run_id)], indent=2
            )
        )
    elif args.command == "export":
        events = EventLedger(args.store).events(args.run_id)
        spans = []
        for event in events:
            payload = event.payload
            context = SpanContext(
                str(payload.get("trace_id", "0" * 32)),
                str(payload.get("span_id", f"{event.sequence:016x}")),
                payload.get("parent_span_id"),
            )
            spans.append(
                Span(
                    context,
                    str(payload.get("name", event.kind)),
                    event.timestamp,
                    float(payload.get("end_time", event.timestamp)),
                    str(payload.get("status", "OK")),
                    payload,
                )
            )
        exporter = OTLPExporter(
            args.endpoint, args.batch_size, args.queue_size, sensitive_fields=args.sensitive_field
        )
        exporter.export(spans)
        report = exporter.shutdown()
        report.update({"run_id": args.run_id, "span_count": len(spans)})
        print(json.dumps(report, sort_keys=True))
    elif args.command == "replay":
        events = EventLedger(args.store).events(args.run_id)
        if not events or events[-1].kind != "llm.completed":
            raise SystemExit("run has no replayable LLM event")
        output = LLMRouter({"mock": MockProvider()}).generate(events[-1].payload["prompt"])
        print(json.dumps({"matches": output == events[-1].payload["output"], "output": output}))
    elif args.command == "eval":
        if args.eval_command == "schedule":
            cases = load_cases(args.cases)
            fixtures = {
                record["id"]: record
                for record in read_jsonl(args.cases)
                if record.get("type") == "case"
            }

            def fixture_runner(case):
                record = fixtures[case.id]
                supplied = record.get("outcome")
                if supplied is not None:
                    return EvaluationOutcome(
                        bool(supplied.get("passed", False)),
                        float(supplied.get("score", 0)),
                        int(supplied.get("tokens", case.token_estimate)),
                        int(supplied.get("duration_ms", case.time_estimate_ms)),
                        supplied.get("details", {}),
                    )
                return EvaluationOutcome(
                    True,
                    1.0,
                    case.token_estimate,
                    case.time_estimate_ms,
                    {"seed": record.get("seed", 0)},
                )

            budget = ResourceBudget(args.max_tokens, args.max_time_ms, args.concurrency)
            run = run_cases(
                cases, fixture_runner, variant=args.variant, run_id=args.run_id, budget=budget
            )
            result = run_record(run)
            output = {"run": result, "comparison": None}
            if args.baseline:
                baseline_records = read_jsonl(args.baseline)
                if len(baseline_records) != 1 or baseline_records[0].get("type") != "run":
                    raise SystemExit("baseline JSONL must contain exactly one run record")
                output["comparison"] = compare_paired(result, baseline_records[0])
            rendered = json.dumps(output, indent=2, sort_keys=True)
            if args.jsonl_output:
                records = [result]
                if output["comparison"] is not None:
                    records.append(
                        {"schema_version": 1, "type": "comparison", **output["comparison"]}
                    )
                write_jsonl(args.jsonl_output, records)
            if args.output:
                Path(args.output).write_text(rendered + "\n", encoding="utf-8")
            else:
                print(rendered)
            return
        if args.eval_command == "corpus":
            result = evaluate_corpus(args.cases, args.traces)
            rendered = json.dumps(result, indent=2, sort_keys=True)
            if args.output:
                Path(args.output).write_text(rendered + "\n", encoding="utf-8")
            else:
                print(rendered)
            return
        if args.eval_command == "compare":
            thresholds = {}
            for entry in args.threshold:
                try:
                    name, value = entry.split("=", 1)
                    thresholds[name] = float(value)
                except ValueError as error:
                    message = f"invalid threshold {entry!r}, expected METRIC=VALUE"
                    raise SystemExit(message) from error
            comparison = compare_replay_runs(
                load_json(args.current), load_json(args.baseline), thresholds
            )
            rendered = json.dumps(comparison, indent=2, sort_keys=True)
            if args.output:
                Path(args.output).write_text(rendered + "\n", encoding="utf-8")
            else:
                print(rendered)
            if comparison["regressed"]:
                raise SystemExit(1)
            return
        if args.eval_command == "report":
            comparison = load_json(args.comparison)
            lines = ["REGRESSION" if comparison.get("regressed") else "PASS"]
            lines.extend(
                f"{item['case_id']}: {item['kind']}"
                + (
                    f" ({item['metric']} +{item['delta']} > {item['threshold']})"
                    if item["kind"] == "threshold_exceeded"
                    else ""
                )
                for item in comparison.get("diagnostics", [])
            )
            print("\n".join(lines))
            if comparison.get("regressed"):
                raise SystemExit(1)
            return
        suite = load_suite(args.suite)
        router = LLMRouter({"mock": MockProvider()})

        def agent(scenario):
            prompt = str(scenario.get("input", ""))
            output = router.generate(prompt)
            return {
                "output": output,
                "input_tokens": len(prompt.split()),
                "output_tokens": len(output.split()),
                "tool_calls": [],
            }

        result = EvalArena(agent).run(suite, pass_k=args.pass_k)
        comparison = compare_results(result, load_suite(args.baseline)) if args.baseline else None
        if args.format == "json":
            rendered = json.dumps(
                {"result": result, "comparison": comparison}, indent=2, sort_keys=True
            )
        else:
            rendered = render_markdown(result, comparison)
        if args.output:
            Path(args.output).write_text(rendered, encoding="utf-8")
        else:
            print(rendered, end="")
    elif args.command == "distributed":
        if args.distributed_command == "replay":
            if args.events and args.events_option:
                parser.error("distributed replay accepts only one JSONL input")
            events_path = args.events_option or args.events
            if args.store:
                if events_path:
                    parser.error("distributed replay accepts either JSONL input or --store")
                from .distributed import Coordinator

                coordinator = Coordinator(args.store)
                print(
                    json.dumps(
                        {"events": coordinator.events(), "tasks": coordinator.state},
                        indent=2,
                        sort_keys=True,
                    )
                )
            else:
                if not events_path:
                    parser.error("distributed replay requires events or --store")
                from .distributed.replay import replay_jsonl

                print(json.dumps(replay_jsonl(events_path), indent=2, sort_keys=True))
        else:
            from .distributed.demo import run_demo

            print(json.dumps(run_demo(args.store, seed=args.seed), indent=2, sort_keys=True))
    elif args.command == "execution":
        from .execution.replay import run_replay

        print(json.dumps(run_replay(), indent=2, sort_keys=True))
    elif args.command == "tool-journal":
        from datetime import UTC, datetime

        from .tool_journal import JsonlJournal

        journal = JsonlJournal(args.journal_file)
        if args.action == "recover":
            journal.recover(datetime.now(UTC).isoformat())
        if args.action == "inspect":
            output = [
                {
                    "invocation_id": item.invocation_id,
                    "idempotency_key": item.idempotency_key,
                    "tool": item.tool,
                    "payload_digest": item.payload_digest,
                    "state": item.state.value,
                }
                for item in sorted(journal.states().values(), key=lambda value: value.invocation_id)
            ]
        else:
            output = journal.recovery_plan()
        print(json.dumps(output, sort_keys=True, indent=2))
    elif args.command == "orchestration":
        from .orchestration import AgentResult, Supervisor, load_plan

        plan = load_plan(args.plan)

        def synthetic(inputs, dependencies):
            return AgentResult(
                True,
                {"value": inputs.get("value", "") or ",".join(sorted(dependencies))},
                evidence=("synthetic://" + str(inputs.get("value", "task")),),
                tokens=int(inputs.get("tokens", 1)),
            )

        agents = {task.agent: synthetic for task in plan.tasks}
        print(json.dumps(Supervisor(plan, agents, args.store).run(), sort_keys=True))
    elif args.command == "approval-inbox":
        from .approval_inbox.cli import run

        run(args)
    elif args.command == "checkpoint":
        from .checkpoints import Checkpoint, CheckpointStore, TaskCheckpoint, plan_recovery
        from .checkpoints.core import (
            DEFAULT_MAX_PAYLOAD_BYTES,
            graph_fingerprint,
            task_fingerprint,
        )
        from .checkpoints.core import (
            FORMAT_VERSION as CHECKPOINT_FORMAT_VERSION,
        )
        from .orchestration import TaskState, load_plan

        if args.checkpoint_command == "validate":
            with Path(args.input).open("rb") as stream:
                payload = stream.read(DEFAULT_MAX_PAYLOAD_BYTES + 1)
            if len(payload) > DEFAULT_MAX_PAYLOAD_BYTES:
                raise SystemExit("checkpoint input exceeds 4 MiB limit")
            try:
                validated = Checkpoint.from_dict(json.loads(payload))
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
                print(json.dumps({"valid": False, "diagnostic": str(error)}, sort_keys=True))
                raise SystemExit(1) from error
            print(json.dumps({"valid": True, "run_id": validated.run_id,
                              "format_version": validated.format_version}, sort_keys=True))
        else:
            store = CheckpointStore(args.store)
            if args.checkpoint_command == "create":
                if args.plan:
                    plan = load_plan(args.plan)
                else:
                    from .orchestration import OrchestrationPlan, TaskSpec

                    plan = OrchestrationPlan(
                        1,
                        "synthetic-recovery",
                        (
                            TaskSpec("collect", "research", input={"query": "sources"}),
                            TaskSpec("analyze", "analyst", ("collect",), {"mode": "brief"}),
                            TaskSpec("report", "writer", ("analyze",), {"format": "markdown"}),
                        ),
                    )
                    plan.validate()
                checkpoint = Checkpoint(
                    CHECKPOINT_FORMAT_VERSION,
                    plan.run_id,
                    graph_fingerprint(plan),
                    tuple(
                        TaskCheckpoint(
                            task.task_id,
                            TaskState.SUCCEEDED.value if index == 0 else TaskState.PENDING.value,
                            task_fingerprint(task),
                            tuple(task.depends_on),
                            (f"artifact://{task.task_id}/result",) if index == 0 else (),
                        )
                        for index, task in enumerate(plan.tasks)
                    ),
                )
                print(json.dumps({"digest": store.put(checkpoint)}, sort_keys=True))
            elif args.checkpoint_command == "inspect":
                print(json.dumps(store.get(args.digest).to_dict(), sort_keys=True))
            elif args.checkpoint_command == "recover":
                from .checkpoints import RestoreCoordinator

                restored = RestoreCoordinator(store, EventLedger(args.events)).restore(
                    args.digest, load_plan(args.plan)
                )
                print(json.dumps(
                    {
                        "recovery": restored.recovery.to_dict(),
                        "state": restored.state,
                        "replayed_events": restored.replayed_events,
                        "diagnostics": list(restored.diagnostics),
                    },
                    sort_keys=True,
                ))
            else:
                saved = store.get(args.digest)
                available_artifacts = None
                if args.artifacts:
                    available_artifacts = set(
                        json.loads(Path(args.artifacts).read_text(encoding="utf-8"))
                    )
                recovery = plan_recovery(saved, load_plan(args.plan), available_artifacts)
                print(json.dumps(recovery.to_dict(), sort_keys=True))
    elif args.command == "memory":
        from .memory import KnowledgeGraph

        graph = KnowledgeGraph(args.store)
        if args.memory_command == "import":
            records = json.loads(Path(args.file).read_text(encoding="utf-8"))
            for record in records:
                for entity_id in (record["subject"], record["object"]):
                    graph.add_entity(entity_id, entity_id)
                graph.assert_fact(**record)
            print(json.dumps({"imported": len(records)}))
        elif args.memory_command == "query":
            records = graph.query_assertions(
                subject=args.subject,
                predicate=args.predicate,
                as_of=args.as_of,
                observed_as_of=args.observed_as_of,
            )
            print(json.dumps([record.__dict__ for record in records], indent=2))
        else:
            print(
                json.dumps(
                    [
                        record.__dict__
                        for record in graph.assertion_history(args.subject, args.predicate)
                    ],
                    indent=2,
                )
            )
    elif args.command == "knowledge":
        from .knowledge import EvidenceGraph

        graph = EvidenceGraph(args.store)
        if args.knowledge_command == "ingest":
            events = EventLedger(args.trace_store).events(args.run_id)
            if not events:
                raise SystemExit(f"no recorded events for run {args.run_id!r}")
            counts = graph.ingest(args.run_id, events)
            print(json.dumps({"run_id": args.run_id, "ingested": counts}, sort_keys=True))
        elif args.knowledge_command == "explain":
            print(json.dumps(graph.explanation(args.claim_id, args.max_hops), sort_keys=True))
        else:
            report = {
                "report": graph.report,
                "claims": graph.claims_report,
                "contradictions": graph.contradictions,
            }[args.knowledge_command]()
            rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
            if args.output:
                Path(args.output).write_text(rendered, encoding="utf-8")
            else:
                print(rendered, end="")
    else:
        print(json.dumps({"status": "ready", "providers": ["mock"]}))


if __name__ == "__main__":
    main()
