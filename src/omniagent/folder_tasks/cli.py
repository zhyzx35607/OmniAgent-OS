"""CLI for local folder-task runs and its web interface."""

from __future__ import annotations

import argparse
import json
import time
import zipfile
from pathlib import Path, PurePosixPath

from ..clarifications import ClarificationStore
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
    parser = argparse.ArgumentParser(prog="python -m omniagent.folder_tasks")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="apply one instruction to every Markdown/text file")
    run.add_argument("--input", required=True, help="source folder")
    run.add_argument("--instruction-file", required=True, help="text file with the instruction")
    run.add_argument("--out", required=True, help="directory for source-associated outputs and ZIP")
    run.add_argument("--policy", help="existing OmniAgent policy JSON")
    web = commands.add_parser("web", help="serve the local folder-task application")
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", default=8765, type=int)
    web.add_argument("--data-dir", default=".folder_tasks")
    web.add_argument("--policy", help="existing OmniAgent policy JSON")
    questions = commands.add_parser("questions", help="list pending user questions")
    questions.add_argument("--data-dir", default=".folder_tasks")
    answer = commands.add_parser("answer", help="answer a pending question and resume its task")
    answer.add_argument("question_id")
    answer.add_argument("answer")
    answer.add_argument("--data-dir", default=".folder_tasks")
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
    serve(args.host, args.port, args.data_dir, policy=load_policy(args.policy))
    return 0
