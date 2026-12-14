"""CLI for tasks with selected local files."""

from __future__ import annotations

import argparse
import base64
import json
import time
from pathlib import Path

from ..folder_tasks.manager import FolderTaskManager
from ..folder_tasks.runner import load_policy
from .local_inventory import scan_directory


def run_files(
    files: list[str],
    instruction_file: str,
    out_dir: str,
    *,
    execution: str = "agent",
    policy_file: str | None = None,
) -> int:
    instruction_path = Path(instruction_file)
    if not instruction_path.is_file():
        raise ValueError(f"instruction file does not exist: {instruction_file}")
    attachments = []
    for file_name in files:
        source = Path(file_name).expanduser()
        if not source.is_file():
            raise ValueError(f"attachment file does not exist: {file_name}")
        attachments.append({
            "path": source.name,
            "content_base64": base64.b64encode(source.read_bytes()).decode("ascii"),
        })

    output = Path(out_dir)
    output.mkdir(parents=True, exist_ok=True)
    runtime_dir = output / ".runtime"
    manager = FolderTaskManager(runtime_dir, policy=load_policy(policy_file))
    run = manager.start_run(
        instruction_path.read_text(encoding="utf-8"),
        [],
        attachments,
        execution,
    )
    run_id = run["run_id"]
    approval_path = runtime_dir / "approvals.json"
    reported_approvals: set[str] = set()
    reported_questions: set[str] = set()
    while True:
        manager.wait(run_id, timeout=0.5)
        run = manager.get_run(run_id)
        task = run["documents"][0]
        if task["status"] == "awaiting_approval" and task["approval_id"] not in reported_approvals:
            print(
                f"此任务需要审批。请运行 `omniagent approval-inbox show "
                f"{task['approval_id']} --store {approval_path}` 查看，再批准或拒绝。",
                flush=True,
            )
            reported_approvals.add(task["approval_id"])
        for question in manager.list_clarifications("pending"):
            if question["run_id"] == run_id and question["id"] not in reported_questions:
                print(
                    f"需要补充信息：{question['question']}\n"
                    f"请运行 `omniagent folder-tasks answer {question['id']} "
                    f'"你的回答" --data-dir {runtime_dir}` 继续任务。',
                    flush=True,
                )
                reported_questions.add(question["id"])
        if task["status"] in {"succeeded", "failed"}:
            break
        time.sleep(0.5)

    manifest = {"run_id": run_id, "execution": execution, "inputs": run["inputs"], "artifacts": []}
    for artifact in run["artifacts"]:
        if artifact["status"] != "completed":
            continue
        content, filename, _media_type = manager.artifact_content(run_id, artifact["id"])
        target = output / artifact["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        manifest["artifacts"].append({"path": artifact["path"], "file": filename})
    if run["artifacts"]:
        (output / "results.zip").write_bytes(manager.artifacts_zip(run_id))
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(json.dumps({
        "run_id": run_id,
        "execution": execution,
        "status": run["status"],
        "out_dir": str(output),
        "artifacts": manifest["artifacts"],
        "approvals": str(approval_path),
    }, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if run["status"] == "completed" else 1


def run_inventory(input_dir: str, out_dir: str) -> int:
    source = Path(input_dir).expanduser().resolve(strict=True)
    output = Path(out_dir).expanduser().resolve()
    if not source.is_dir():
        raise ValueError(f"input path is not a directory: {input_dir}")
    if source == output or source.is_relative_to(output) or output.is_relative_to(source):
        raise ValueError("input and output directories must be separate")

    entries = scan_directory(source)
    output.mkdir(parents=True, exist_ok=True)
    runtime_dir = output / ".runtime"
    manager = FolderTaskManager(runtime_dir)
    run = manager.start_run(
        "生成本地文件清单和分类报告。",
        execution="local",
        local_task="inventory",
        local_task_data=entries,
    )
    run_id = run["run_id"]
    manager.wait(run_id)
    run = manager.get_run(run_id)

    manifest = {
        "run_id": run_id,
        "execution": "local",
        "local_task": "inventory",
        "file_count": len(entries),
        "artifacts": [],
    }
    for artifact in run["artifacts"]:
        if artifact["status"] != "completed":
            continue
        content, filename, _media_type = manager.artifact_content(run_id, artifact["id"])
        target = output / artifact["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        manifest["artifacts"].append({"path": artifact["path"], "file": filename})
    if run["artifacts"]:
        (output / "results.zip").write_bytes(manager.artifacts_zip(run_id))
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(json.dumps({
        "run_id": run_id,
        "execution": "local",
        "status": run["status"],
        "out_dir": str(output),
        "artifacts": manifest["artifacts"],
    }, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if run["status"] == "completed" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="omniagent file-tasks",
        description="运行本地附件任务、CSV 合并或文件清单。",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="运行一条带本地附件的任务")
    run.add_argument(
        "--file",
        action="append",
        required=True,
        metavar="路径",
        help="要附加的 Markdown、文本或 CSV 文件，可重复指定",
    )
    run.add_argument("--instruction-file", required=True, metavar="路径", help="任务指令文件")
    run.add_argument("--out", required=True, metavar="目录", help="生成文件和运行副本的目录")
    run.add_argument(
        "--execution",
        choices=("local", "agent"),
        default="agent",
        help="执行方式：agent 调用代理，local 本地合并多个 CSV（默认：agent）",
    )
    run.add_argument("--policy", metavar="路径", help="OmniAgent 策略 JSON 文件")
    inventory = commands.add_parser("inventory", help="扫描独立目录并生成分类清单")
    inventory.add_argument("--input", required=True, metavar="目录", help="要扫描的输入目录")
    inventory.add_argument("--out", required=True, metavar="目录", help="清单和运行副本的输出目录")
    args = parser.parse_args(argv)
    if args.command == "inventory":
        return run_inventory(args.input, args.out)
    return run_files(
        args.file,
        args.instruction_file,
        args.out,
        execution=args.execution,
        policy_file=args.policy,
    )
