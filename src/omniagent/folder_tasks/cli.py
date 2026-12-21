"""CLI for local folder-task runs and its web interface."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from ..clarifications import ClarificationStore
from ..cli_help import ChineseArgumentParser
from ..run_output_gallery import ArtifactViewer
from .manager import FolderTaskManager
from .runner import load_policy, scan_documents
from .webapp import serve


def _results_report(manager: FolderTaskManager, run_id: str) -> tuple[str, bool]:
    state = manager.get_run(run_id)
    viewer = ArtifactViewer(manager)
    artifacts = viewer.list_artifacts(run_id)
    run_dir = manager._run_dir(run_id)
    locations = {
        artifact["id"]: run_dir / "artifacts" / f"{artifact['id']}.blob"
        for artifact in state.get("artifacts", [])
        if artifact.get("status") == "completed"
    }
    for document in state.get("documents", []):
        result_file = document.get("result_file")
        if document.get("status") != "succeeded" or not isinstance(result_file, str):
            continue
        artifact_id = hashlib.sha256(
            f"document-result:{run_id}:{document.get('id')}:{result_file}".encode()
        ).hexdigest()[:16]
        locations[artifact_id] = run_dir / "results" / result_file

    status_labels = {
        "completed": "已完成",
        "failed": "失败",
        "cancelled": "已取消",
        "paused": "已暂停",
        "queued": "排队中",
        "running": "运行中",
        "awaiting_answer": "等待答复",
        "awaiting_approval": "等待审批",
        "cancelling": "正在取消",
        "succeeded": "成功",
    }
    execution_labels = {
        "local": "本地执行",
        "agent": "模型代理",
        "task-recipe": "工作流模板",
    }
    documents = state.get("documents", [])
    document_counts: dict[str, int] = {}
    for document in documents:
        status = status_labels.get(document.get("status", "未知"), document.get("status", "未知"))
        document_counts[status] = document_counts.get(status, 0) + 1
    status_summary = "、".join(
        f"{status} {count} 项" for status, count in sorted(document_counts.items())
    ) or "无文档记录"
    created_at = state.get("created_at")
    created = (
        datetime.fromtimestamp(created_at, UTC).isoformat(timespec="seconds")
        if isinstance(created_at, (int, float))
        else "未记录"
    )
    run_status = status_labels.get(state.get("status", "未知"), state.get("status", "未知"))
    lines = [
        "# 任务执行结果报告",
        "",
        f"- 运行编号：`{run_id}`",
        f"- 运行状态：{run_status}",
        f"- 执行方式：{execution_labels.get(state.get('execution'), '未知')}",
        f"- 创建时间（UTC）：{created}",
        f"- 文档处理情况：{status_summary}",
        "",
        "## 结果摘要",
        "",
    ]

    summary_artifact = next(
        (item for item in artifacts if item["name"].casefold() == "summary.md"), None
    )
    has_summary = False
    if summary_artifact is not None:
        try:
            summary = viewer.read_artifact(run_id, summary_artifact["artifact_id"])[0].decode(
                "utf-8"
            )
        except (KeyError, UnicodeDecodeError):
            summary = ""
        if summary.strip():
            lines.extend([summary.strip(), ""])
            has_summary = True
    if not has_summary:
        saved_summary = state.get("summary")
        if isinstance(saved_summary, str) and saved_summary.strip():
            lines.extend([saved_summary.strip(), ""])
        else:
            result_artifact = next(
                (item for item in artifacts if item["kind"] == "markdown"), None
            )
            if result_artifact is not None:
                try:
                    summary = viewer.read_artifact(
                        run_id, result_artifact["artifact_id"]
                    )[0].decode("utf-8")
                except (KeyError, UnicodeDecodeError):
                    summary = ""
                if summary.strip():
                    excerpt = summary.strip()[:2000]
                    if len(summary.strip()) > 2000:
                        excerpt += "\n\n（摘要已截取；完整内容见下方成果文件。）"
                    lines.extend([excerpt, ""])
                else:
                    lines.extend(["暂无可读取的摘要内容。", ""])
            else:
                lines.extend(["暂无可读取的摘要内容。", ""])

    existing_artifacts = []
    for artifact in artifacts:
        location = locations.get(artifact["artifact_id"])
        if location is not None and location.is_file():
            existing_artifacts.append((artifact, location.resolve()))
    lines.extend(["## 实际存在的成果", ""])
    if existing_artifacts:
        lines.extend([
            "| 成果 | 类型 | 大小 | 本地存储位置 |",
            "| --- | --- | ---: | --- |",
        ])
        kind_labels = {
            "markdown": "Markdown",
            "csv": "CSV",
            "text": "文本",
            "image": "图片",
            "other": "其他",
        }
        for artifact, location in existing_artifacts:
            name = artifact["path"].replace("|", "\\|").replace("`", "\\`")
            lines.append(
                f"| `{name}` | {kind_labels.get(artifact['kind'], '其他')} "
                f"| {artifact['size']} 字节 | `{location}` |"
            )
    else:
        lines.extend([
            "目前没有可读取的结果或产物。",
            "",
            "## 排查建议",
            "",
            "- 检查上方运行状态和文档失败原因；如任务仍在等待答复或审批，请先完成对应操作。",
            "- 请确认使用正确的 `--data-dir`；若产物缺失，可重新运行任务。",
        ])
    lines.append("")
    return "\n".join(lines), bool(existing_artifacts)


def _results_bundle(manager: FolderTaskManager, run_id: str, output_path: Path) -> int:
    from ..delivery_bundles import create_task_artifact_bundle

    try:
        content = create_task_artifact_bundle(manager, run_id)
        output = output_path.expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(content)
    except KeyError as error:
        message = (
            f"未找到运行记录：{run_id}"
            if error.args == (run_id,)
            else "无法读取本次运行的成果文件，请检查产物记录和数据目录。"
        )
        raise SystemExit(message) from error
    except OSError as error:
        raise SystemExit("无法读写任务成果归档，请检查数据目录和输出路径。") from error
    except ValueError as error:
        raise SystemExit(str(error)) from error
    print(f"任务成果归档已导出：{output}")
    return 0


def run_folder(input_dir: str, instruction_file: str, out_dir: str,
               policy_file: str | None = None) -> int:
    instruction_path = Path(instruction_file)
    if not instruction_path.is_file():
        raise ValueError(f"instruction file does not exist: {instruction_file}")
    instruction = instruction_path.read_text(encoding="utf-8")
    documents = scan_documents(input_dir)
    output = Path(out_dir)
    output.mkdir(parents=True, exist_ok=True)
    policy = load_policy(policy_file)
    return _run_folder_with_manager(documents, instruction, instruction_path, output, policy)


def _run_folder_with_manager(documents, instruction, instruction_path, output, policy) -> int:
    runtime_dir = output / ".runtime"
    manager = FolderTaskManager(runtime_dir, policy=policy)
    run = manager.start_run(
        instruction,
        [{"path": document.path, "content": document.content} for document in documents],
    )
    run_id = run["run_id"]
    inbox_path = runtime_dir / "approvals.json"
    reported_approvals = set()
    reported_questions = set()
    while True:
        manager.wait(run_id, timeout=0.5)
        run = manager.get_run(run_id)
        pending = [
            document for document in run["documents"]
            if document["status"] == "awaiting_approval"
        ]
        for document in pending:
            if document["approval_id"] not in reported_approvals:
                print(
                    f"Approval required for {document['path']}. Review with "
                    f"`omniagent approval-inbox show {document['approval_id']} "
                    f"--store {inbox_path}` then approve or reject it.",
                    flush=True,
                )
                reported_approvals.add(document["approval_id"])
        pending_questions = manager.list_clarifications("pending")
        for question in pending_questions:
            if question["run_id"] == run_id and question["id"] not in reported_questions:
                print(
                    f"Needs your answer for {question['document_path']}: "
                    f"{question['question']}\n"
                    f"Answer with `omniagent folder-tasks answer {question['id']} "
                    f"\"YOUR ANSWER\" --data-dir {runtime_dir}`.",
                    flush=True,
                )
                if question["choices"]:
                    print("Choices: " + ", ".join(question["choices"]), flush=True)
                if question["explanation"]:
                    print(question["explanation"], flush=True)
                reported_questions.add(question["id"])
        active = any(
            document["status"] in {"queued", "running", "awaiting_answer"}
            for document in run["documents"]
        )
        if not pending and not active and not any(
            question["run_id"] == run_id for question in pending_questions
        ):
            break
        time.sleep(0.5)

    manifest = []
    with zipfile.ZipFile(output / "results.zip", "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for item in run["documents"]:
            record = {"source": item["path"], "status": item["status"]}
            if item["status"] == "succeeded":
                text, _ = manager.result_text(run_id, item["id"])
                target = output / (item["path"] + ".result.md")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
                bundle.write(target, PurePosixPath("results", item["path"] + ".result.md"))
                record["result"] = target.relative_to(output).as_posix()
            else:
                record["error"] = item.get("error") or {
                    "type": "awaiting_approval",
                    "approval_id": item.get("approval_id"),
                }
            manifest.append(record)
        bundle.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
    (output / "manifest.json").write_text(json.dumps({
        "run_id": run_id,
        "instruction_file": instruction_path.name,
        "documents": manifest,
    }, indent=2, sort_keys=True), encoding="utf-8")
    completed = sum(item["status"] == "succeeded" for item in run["documents"])
    failed = len(documents) - completed
    print(json.dumps({
        "run_id": run_id,
        "out_dir": str(output),
        "completed": completed,
        "failed": failed,
        "approvals": str(inbox_path),
    }, indent=2, sort_keys=True))
    return 0 if completed == len(documents) else 1


def main(argv: list[str] | None = None) -> int:
    parser = ChineseArgumentParser(
        prog="omniagent folder-tasks",
        description="运行文件任务、查看产物或导出运行成果包。",
        add_help=False,
    )
    parser._positionals.title = "位置参数"
    parser._optionals.title = "选项"
    parser.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="将一条指令应用于 Markdown 或文本文件")
    run.add_argument("--input", required=True, help="源文件夹")
    run.add_argument("--instruction-file", required=True, help="包含任务指令的文本文件")
    run.add_argument("--out", required=True, help="保存结果文件和 ZIP 的目录")
    run.add_argument("--policy", help="OmniAgent 策略 JSON 文件")
    web = commands.add_parser("web", help="启动本地文件任务界面")
    web._positionals.title = "位置参数"
    web._optionals.title = "选项"
    next(action for action in web._actions if isinstance(action, argparse._HelpAction)).help = (
        "显示此帮助信息并退出"
    )
    web.add_argument("--host", default="127.0.0.1", help="本地监听地址")
    web.add_argument("--port", default=8765, type=int, help="本地监听端口")
    web.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
    web.add_argument("--policy", help="OmniAgent 策略 JSON 文件")
    questions = commands.add_parser("questions", help="列出等待答复的问题")
    questions.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
    answer = commands.add_parser("answer", help="回答问题并继续运行任务")
    answer.add_argument("question_id")
    answer.add_argument("answer")
    answer.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
    results = commands.add_parser("results", help="导出运行结果报告或 ZIP")
    result_actions = results.add_subparsers(dest="results_command", required=True)
    result_report = result_actions.add_parser(
        "report",
        help="导出可读的 Markdown 运行报告",
        description="将运行状态、结果摘要和当前实际存在的成果位置导出为 Markdown 报告。",
    )
    result_report.add_argument("run_id", metavar="运行编号", help="要导出的运行编号")
    result_report.add_argument(
        "output", metavar="报告路径", type=Path, help="Markdown 报告保存路径"
    )
    result_report.add_argument(
        "--data-dir", default=".folder_tasks", metavar="数据目录", help="运行数据目录"
    )
    result_export = result_actions.add_parser(
        "export",
        help="导出文档结果或成果文件为 ZIP",
        description="将指定运行的已完成文档结果和运行清单导出为 ZIP 文件。",
    )
    result_export.add_argument("run_id", metavar="运行编号", help="要导出的运行编号")
    result_export.add_argument("output", metavar="ZIP路径", type=Path, help="ZIP 保存路径")
    result_export.add_argument(
        "--data-dir", default=".folder_tasks", metavar="数据目录", help="运行数据目录"
    )
    result_bundle = result_actions.add_parser(
        "bundle",
        help="归档任务离线交接页、运行结果和实际成果文件",
        description=(
            "将任务说明、运行状态、结果摘要、文档处理结果、实际成果和文件清单保存为 ZIP 归档。"
            "解压后用浏览器打开顶层 index.html，即可离线查看交接页及成果链接，无需启动服务。"
            "缺失或不可读取的成果会明确列出；运行失败或尚未完成时也可归档当前结果，"
            "导出成功不代表任务已完成或执行成功。没有可读取成果时仍保存任务记录，并明确说明无产物。"
        ),
    )
    result_bundle.add_argument("run_id", metavar="运行编号", help="要归档的运行编号")
    result_bundle.add_argument("output", metavar="ZIP路径", type=Path, help="任务成果归档保存路径")
    result_bundle.add_argument(
        "--data-dir", default=".folder_tasks", metavar="数据目录", help="运行数据目录"
    )
    artifacts = commands.add_parser(
        "artifacts",
        help="查看或导出本次运行的成果",
        description="从运行登记中列出、预览、下载或导出实际成果文件。",
    )
    artifact_actions = artifacts.add_subparsers(dest="artifact_command", required=True)
    listing = artifact_actions.add_parser(
        "list",
        help="列出已登记且存在的运行产物",
        description="列出指定运行中登记且仍可读取的成果文件。",
    )
    listing.add_argument("run_id", metavar="运行编号", help="要查询的运行编号")
    listing.add_argument(
        "--data-dir", default=".folder_tasks", metavar="数据目录", help="运行数据目录"
    )
    preview = artifact_actions.add_parser(
        "preview",
        help="在终端预览文本类运行产物",
        description="在终端预览 UTF-8 文本、JSON 或 SVG 成果。",
    )
    preview.add_argument("run_id", metavar="运行编号", help="要查询的运行编号")
    preview.add_argument("artifact_id", metavar="成果编号", help="可从 list 输出中获取")
    preview.add_argument(
        "--data-dir", default=".folder_tasks", metavar="数据目录", help="运行数据目录"
    )
    download = artifact_actions.add_parser(
        "download",
        help="下载单个运行产物",
        description="把指定运行产物保存到本地文件。",
    )
    download.add_argument("run_id", metavar="运行编号", help="要查询的运行编号")
    download.add_argument("artifact_id", metavar="成果编号", help="可从 list 输出中获取")
    download.add_argument("output", metavar="保存路径", type=Path, help="产物保存路径")
    download.add_argument(
        "--data-dir", default=".folder_tasks", metavar="数据目录", help="运行数据目录"
    )
    export = artifact_actions.add_parser(
        "export",
        help="导出所选成果和中文说明为 ZIP 交付包",
        description="按成果编号打包文件，并写入中文交付说明和文件清单。",
    )
    export.add_argument("run_id", metavar="运行编号", help="要导出的运行编号")
    export.add_argument("output", metavar="ZIP路径", type=Path, help="成果 ZIP 保存路径")
    export.add_argument(
        "--artifact-id",
        action="append",
        required=True,
        metavar="成果编号",
        help="要交付的成果编号，可重复指定",
    )
    export.add_argument("--package-name", default="任务成果包", metavar="包名", help="交付包名称")
    export_note = export.add_mutually_exclusive_group()
    export_note.add_argument("--note", metavar="说明", help="填写简体中文交付说明")
    export_note.add_argument(
        "--note-file", metavar="说明文件", help="从 UTF-8 文本文件读取交付说明"
    )
    export.add_argument(
        "--data-dir", default=".folder_tasks", metavar="数据目录", help="运行数据目录"
    )
    args = parser.parse_args(argv)
    if args.command == "run":
        return run_folder(args.input, args.instruction_file, args.out, args.policy)
    if args.command == "questions":
        store = ClarificationStore(Path(args.data_dir) / "clarifications")
        print(json.dumps(store.list("pending"), ensure_ascii=False, indent=2))
        return 0
    if args.command == "answer":
        store = ClarificationStore(Path(args.data_dir) / "clarifications")
        try:
            record = store.answer(args.question_id, args.answer)
        except (KeyError, ValueError) as error:
            raise SystemExit(str(error)) from error
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0
    if args.command == "results":
        manager = FolderTaskManager(args.data_dir)
        if args.results_command == "bundle":
            return _results_bundle(manager, args.run_id, args.output)
        try:
            if args.results_command == "report":
                report, has_artifacts = _results_report(manager, args.run_id)
                output = args.output.expanduser()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(report, encoding="utf-8")
                print(f"任务结果报告已导出：{output}")
                if not has_artifacts:
                    print("提示：没有可读取的成果，请查看报告中的排查建议。")
                return 0
            content = manager.results_zip(args.run_id)
            output = args.output.expanduser()
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(content)
        except KeyError as error:
            raise SystemExit(f"未找到运行记录：{args.run_id}") from error
        except OSError as error:
            raise SystemExit("无法读取运行结果或写入 ZIP，请检查数据目录和输出路径。") from error
        except ValueError as error:
            raise SystemExit(str(error)) from error
        print(f"运行结果已导出：{output}")
        return 0
    if args.command == "artifacts":
        try:
            viewer = ArtifactViewer(FolderTaskManager(args.data_dir))
            if args.artifact_command == "list":
                print(
                    json.dumps(
                        viewer.list_artifacts(args.run_id),
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            if args.artifact_command == "preview":
                content, _, media_type = viewer.read_artifact(args.run_id, args.artifact_id)
                media_type = media_type.split(";", 1)[0].strip().lower()
                if not (
                    media_type.startswith("text/")
                    or media_type in {"application/json", "image/svg+xml"}
                ):
                    raise ValueError(f"此产物类型不支持终端预览：{media_type}")
                try:
                    sys.stdout.write(content.decode("utf-8"))
                except UnicodeDecodeError as error:
                    raise ValueError("此产物不是 UTF-8 文本，无法在终端预览") from error
                return 0
            if args.artifact_command == "download":
                content, filename, _ = viewer.read_artifact(args.run_id, args.artifact_id)
                output = args.output.expanduser()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(content)
                print(f"已下载产物 {filename}：{output}")
                return 0
            from ..delivery_bundles import create_delivery_bundle

            note = args.note or ""
            if args.note_file:
                try:
                    note = Path(args.note_file).expanduser().read_text(encoding="utf-8")
                except (OSError, UnicodeError) as error:
                    raise SystemExit(f"无法读取交付说明文件：{error}") from error
            content = create_delivery_bundle(
                viewer.manager,
                args.run_id,
                args.artifact_id,
                package_name=args.package_name,
                note=note,
            )
            output = args.output.expanduser()
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(content)
        except KeyError as error:
            if error.args and error.args[0] == args.run_id:
                message = f"未找到运行记录：{args.run_id}。请先使用 artifacts list 查看可交付成果。"
            elif error.args and error.args[0] == "run artifact not found":
                message = "未找到运行产物，请先使用 artifacts list 查看可交付成果。"
            else:
                message = str(error)
            raise SystemExit(message) from error
        except OSError as error:
            raise SystemExit("无法读写成果或交付包，请检查数据目录和输出路径。") from error
        except ValueError as error:
            raise SystemExit(str(error)) from error
        print(f"成果包已导出：{output}")
        return 0
    serve(args.host, args.port, args.data_dir, policy=load_policy(args.policy))
    return 0
