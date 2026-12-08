"""CLI for local folder-task runs and its web interface."""

from __future__ import annotations

import argparse
import json
import sys
import time
import zipfile
from pathlib import Path, PurePosixPath

from ..artifact_viewer import ArtifactViewer
from ..clarifications import ClarificationStore
from ..workflow_schedules import WorkflowScheduleRunner
from .manager import FolderTaskManager
from .runner import load_policy, scan_documents
from .webapp import serve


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
    parser = argparse.ArgumentParser(
        prog="python -m omniagent.folder_tasks",
        description="运行文件任务、查看产物或导出运行成果包。",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="将一条指令应用于 Markdown 或文本文件")
    run.add_argument("--input", required=True, help="源文件夹")
    run.add_argument("--instruction-file", required=True, help="包含任务指令的文本文件")
    run.add_argument("--out", required=True, help="保存结果文件和 ZIP 的目录")
    run.add_argument("--policy", help="OmniAgent 策略 JSON 文件")
    web = commands.add_parser("web", help="启动本地文件任务界面")
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", default=8765, type=int)
    web.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
    web.add_argument("--policy", help="OmniAgent 策略 JSON 文件")
    questions = commands.add_parser("questions", help="列出等待答复的问题")
    questions.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
    answer = commands.add_parser("answer", help="回答问题并继续运行任务")
    answer.add_argument("question_id")
    answer.add_argument("answer")
    answer.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
    artifacts = commands.add_parser("artifacts", help="查看或导出本次运行的成果")
    artifact_actions = artifacts.add_subparsers(dest="artifact_command", required=True)
    listing = artifact_actions.add_parser("list", help="列出已登记且存在的运行产物")
    listing.add_argument("run_id", help="运行编号")
    listing.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
    preview = artifact_actions.add_parser("preview", help="在终端预览文本类运行产物")
    preview.add_argument("run_id", help="运行编号")
    preview.add_argument("artifact_id", help="产物编号，可从 list 输出中获取")
    preview.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
    download = artifact_actions.add_parser("download", help="下载单个运行产物")
    download.add_argument("run_id", help="运行编号")
    download.add_argument("artifact_id", help="产物编号，可从 list 输出中获取")
    download.add_argument("output", type=Path, help="产物保存路径")
    download.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
    export = artifact_actions.add_parser("export", help="导出所选成果和中文说明为 ZIP 交付包")
    export.add_argument("run_id", help="运行编号")
    export.add_argument("output", type=Path, help="成果 ZIP 保存路径")
    export.add_argument(
        "--artifact-id", action="append", required=True, help="要交付的成果编号，可重复指定"
    )
    export.add_argument("--package-name", default="任务成果包", help="交付包名称")
    export_note = export.add_mutually_exclusive_group()
    export_note.add_argument("--note", help="填写简体中文交付说明")
    export_note.add_argument("--note-file", help="从 UTF-8 文本文件读取交付说明")
    export.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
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
    if args.command == "artifacts":
        viewer = ArtifactViewer(FolderTaskManager(args.data_dir))
        try:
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
                note = Path(args.note_file).expanduser().read_text(encoding="utf-8")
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
        except (KeyError, OSError, ValueError) as error:
            raise SystemExit(str(error)) from error
        print(f"成果包已导出：{output}")
        return 0
    schedule_runner = WorkflowScheduleRunner(args.data_dir)
    schedule_runner.start()
    try:
        serve(args.host, args.port, args.data_dir, policy=load_policy(args.policy))
    finally:
        schedule_runner.stop()
    return 0
