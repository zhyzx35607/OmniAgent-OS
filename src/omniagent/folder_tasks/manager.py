"""In-process web runs with local source and result persistence."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import mimetypes
import re
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from ..approval_inbox import ApprovalItem, ArtifactChange, Inbox, record_run_review
from ..clarifications import ClarificationStore
from ..file_tasks.attachments import FileAttachment, normalize_attachments
from ..file_tasks.local_csv import GeneratedFile, combine_csv_files
from ..file_tasks.local_inventory import inventory_artifacts, normalize_inventory_entries
from ..file_tasks.runtime import attachment_document
from ..policy import Decision, Policy, evaluate
from ..run_controls import RunControl
from ..trace import EventLedger
from .runner import FolderDocument, normalize_documents, run_documents


def _response_artifacts(response: str) -> list[GeneratedFile]:
    """Publish text files from an agent response using the documented JSON file shape."""
    artifacts = [GeneratedFile("result.md", "text/markdown", response.encode("utf-8"))]
    candidate = response.strip()
    if candidate.startswith("```json") and candidate.endswith("```"):
        candidate = candidate.removeprefix("```json").removesuffix("```").strip()
    try:
        payload = json.loads(candidate)
    except json.JSONDecodeError:
        return artifacts
    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, list):
        return artifacts
    for index, item in enumerate(files):
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ValueError(f"files[{index}] must include a path")
        if not isinstance(item.get("content"), str):
            raise ValueError(f"files[{index}].content must be text")
        media_type = item.get("media_type") or mimetypes.guess_type(item["path"])[0]
        if not isinstance(media_type, str) or not media_type:
            raise ValueError(f"files[{index}].media_type must be text")
        artifacts.append(
            GeneratedFile(item["path"], media_type, item["content"].encode("utf-8"))
        )
    if len({item.path for item in artifacts}) != len(artifacts):
        raise ValueError("generated artifact paths must be unique, including result.md")
    return artifacts


class FolderTaskManager:
    def __init__(self, data_dir: str | Path, *, policy: Policy | None = None):
        self.root = Path(data_dir).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.policy = policy
        self.inbox = Inbox(self.root / "approvals.json")
        self.clarifications = ClarificationStore(self.root / "clarifications")
        self._lock = threading.RLock()
        self._runs: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, list[threading.Thread]] = {}
        self._controls: dict[str, RunControl] = {}
        self._load_runs()

    def _load_runs(self) -> None:
        for state_path in sorted((self.root / "runs").glob("*/state.json")):
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(state, dict) and isinstance(state.get("run_id"), str):
                interrupted = state.get("status") in {
                    "queued", "running", "paused", "cancelling",
                    "awaiting_answer", "awaiting_approval",
                }
                for document in state.get("documents", []):
                    if interrupted and document.get("status") in {
                        "queued", "running", "paused", "awaiting_answer",
                        "awaiting_approval",
                    }:
                        document["status"] = "failed"
                        document["error"] = {
                            "type": "interrupted",
                            "message": "Restart the run to retry.",
                        }
                if interrupted:
                    state["status"] = "failed"
                    state["control_status"] = "interrupted"
                    state.setdefault("control_log", []).append({
                        "action": "interrupted",
                        "status": "failed",
                        "timestamp": time.time(),
                    })
                    state_path.write_text(
                        json.dumps(state, indent=2, sort_keys=True), encoding="utf-8"
                    )
                self._runs[state["run_id"]] = state

    def _run_dir(self, run_id: str) -> Path:
        return self.root / "runs" / run_id

    @staticmethod
    def _declared_artifacts(values: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        if values is None:
            return []
        if not isinstance(values, list):
            raise ValueError("产物声明必须是列表")
        records = []
        paths = set()
        for index, item in enumerate(values):
            if not isinstance(item, dict):
                raise ValueError(f"第 {index + 1} 项产物声明必须是对象")
            path = item.get("path")
            display_name = item.get("display_name")
            source_step = item.get("source_step")
            source_step_name = item.get("source_step_name")
            if not isinstance(path, str) or not path.strip() or "\x00" in path:
                raise ValueError(f"第 {index + 1} 项产物声明需要有效的相对文件路径")
            path = path.replace("\\", "/")
            parsed_path = PurePosixPath(path)
            if (
                parsed_path.is_absolute()
                or PureWindowsPath(path).drive
                or not parsed_path.parts
                or any(part in {"", ".", ".."} for part in parsed_path.parts)
            ):
                raise ValueError(f"产物路径必须位于本次运行工作目录内：{path!r}")
            path = parsed_path.as_posix()
            if path in paths:
                raise ValueError(f"产物路径不能重复：{path!r}")
            if not isinstance(display_name, str) or not display_name.strip():
                raise ValueError(f"第 {index + 1} 项产物声明需要显示名称")
            if not isinstance(source_step, str) or not source_step.strip():
                raise ValueError(f"第 {index + 1} 项产物声明需要生成步骤")
            if source_step_name is not None and (
                not isinstance(source_step_name, str) or not source_step_name.strip()
            ):
                raise ValueError(
                    f"第 {index + 1} 项产物声明的步骤名称不能为空"
                )
            paths.add(path)
            records.append({
                "path": path,
                "display_name": display_name.strip(),
                "source_step": source_step.strip(),
                "source_step_name": source_step_name.strip()
                if isinstance(source_step_name, str)
                else None,
                "size": None,
                "status": "missing",
                "artifact_id": None,
            })
        return records

    def _workspace_file(self, run_id: str, path: PurePosixPath) -> Path:
        workspace = (self._run_dir(run_id) / "workspace").resolve()
        destination = workspace.joinpath(*path.parts).resolve()
        if not destination.is_relative_to(workspace):
            raise ValueError(f"产物路径必须位于本次运行工作目录内：{path}")
        return destination

    def _save(self, state: dict[str, Any]) -> None:
        state_path = self._run_dir(state["run_id"]) / "state.json"
        temporary = state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
        temporary.replace(state_path)

    def start_run(
        self,
        instruction: str,
        documents: list[dict[str, Any]] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        execution: str = "agent",
        declared_artifacts: list[dict[str, Any]] | None = None,
        local_task: str | None = None,
        local_task_data: Any = None,
    ) -> dict[str, Any]:
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("instruction must not be empty")
        artifact_declarations = self._declared_artifacts(declared_artifacts)
        if local_task is not None:
            if local_task != "inventory":
                raise ValueError(f"unsupported local task: {local_task}")
            if execution != "local" or documents or attachments:
                raise ValueError(
                    "local inventory requires local execution without file attachments"
                )
            return self._start_inventory_run(
                instruction, local_task_data, artifact_declarations
            )
        if local_task_data is not None:
            raise ValueError("local task data requires a local task type")
        if attachments is not None:
            if documents:
                raise ValueError("provide folder documents or file attachments, not both")
            if execution not in {"local", "agent"}:
                raise ValueError("execution must be local or agent")
            return self._start_file_run(
                instruction, attachments, execution, artifact_declarations
            )
        if execution != "agent":
            raise ValueError("local execution requires file attachments")
        normalized = normalize_documents(documents)
        run_id = uuid.uuid4().hex[:16]
        run_dir = self._run_dir(run_id)
        (run_dir / "sources").mkdir(parents=True)
        (run_dir / "results").mkdir()
        if artifact_declarations:
            (run_dir / "workspace").mkdir()
        (run_dir / "instruction.txt").write_text(instruction, encoding="utf-8")
        state = {
            "schema_version": 1,
            "run_id": run_id,
            "created_at": time.time(),
            "status": "queued",
            "execution": "agent",
            "control_status": "running",
            "control_log": [],
            "inputs": [],
            "artifacts": [],
            "declared_artifacts": artifact_declarations,
            "documents": [
                {
                    "id": document.document_id,
                    "document_id": document.document_id,
                    "path": document.path,
                    "status": "queued",
                    "attempts": 0,
                    "error": None,
                    "clarification_ids": [],
                }
                for document in normalized
            ],
        }
        for document in normalized:
            (run_dir / "sources" / f"{document.document_id}.txt").write_text(
                document.content, encoding="utf-8"
            )
        with self._lock:
            self._runs[run_id] = state
            self._controls[run_id] = RunControl()
            self._save(state)
        self._launch(run_id, [document.document_id for document in normalized])
        return self.get_run(run_id)

    def _start_file_run(
        self,
        instruction: str,
        values: list[dict[str, Any]],
        execution: str,
        declared_artifacts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        attachments = normalize_attachments(values)
        run_id = uuid.uuid4().hex[:16]
        task_id = hashlib.sha256(f"{run_id}:file-task".encode()).hexdigest()[:16]
        run_dir = self._run_dir(run_id)
        inputs_dir = run_dir / "inputs"
        inputs_dir.mkdir(parents=True)
        (run_dir / "artifacts").mkdir()
        (run_dir / "results").mkdir()
        if declared_artifacts:
            (run_dir / "workspace").mkdir()
        (run_dir / "instruction.txt").write_text(instruction, encoding="utf-8")
        for attachment in attachments:
            target = inputs_dir.joinpath(*PurePosixPath(attachment.path).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(attachment.content)
        state = {
            "schema_version": 1,
            "run_id": run_id,
            "created_at": time.time(),
            "status": "queued",
            "execution": execution,
            "control_status": "running",
            "control_log": [],
            "file_task": True,
            "inputs": [item.to_dict() for item in attachments],
            "artifacts": [],
            "declared_artifacts": declared_artifacts,
            "documents": [{
                "id": task_id,
                "document_id": task_id,
                "path": "Attached files",
                "status": "queued",
                "attempts": 0,
                "error": None,
                "clarification_ids": [],
            }],
        }
        with self._lock:
            self._runs[run_id] = state
            if execution == "agent":
                self._controls[run_id] = RunControl()
            self._save(state)
        self._launch(run_id, [task_id])
        return self.get_run(run_id)

    def _start_inventory_run(
        self,
        instruction: str,
        values: Any,
        declared_artifacts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        entries = normalize_inventory_entries(values)
        run_id = uuid.uuid4().hex[:16]
        task_id = hashlib.sha256(f"{run_id}:file-inventory".encode()).hexdigest()[:16]
        run_dir = self._run_dir(run_id)
        inputs_dir = run_dir / "inputs"
        inputs_dir.mkdir(parents=True)
        (run_dir / "artifacts").mkdir()
        (run_dir / "results").mkdir()
        if declared_artifacts:
            (run_dir / "workspace").mkdir()
        (run_dir / "instruction.txt").write_text(instruction, encoding="utf-8")
        (inputs_dir / "inventory.json").write_text(
            json.dumps(entries, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        state = {
            "schema_version": 1,
            "run_id": run_id,
            "created_at": time.time(),
            "status": "queued",
            "execution": "local",
            "control_status": "running",
            "control_log": [],
            "file_task": True,
            "local_task": "inventory",
            "inputs": [],
            "artifacts": [],
            "declared_artifacts": declared_artifacts,
            "documents": [{
                "id": task_id,
                "document_id": task_id,
                "path": "Local file inventory",
                "status": "queued",
                "attempts": 0,
                "error": None,
                "clarification_ids": [],
            }],
        }
        with self._lock:
            self._runs[run_id] = state
            self._save(state)
        self._launch(run_id, [task_id])
        return self.get_run(run_id)

    def _launch(self, run_id: str, document_ids: list[str]) -> None:
        runnable_ids = []
        approved_rule_indexes = {}
        with self._lock:
            state = self._runs[run_id]
            if state.get("execution") == "agent":
                self._controls.setdefault(run_id, RunControl())
            for document_id in document_ids:
                document = self._document_record(state, document_id)
                attempt = document["attempts"] + 1
                execution_run_id = f"{run_id}-{document_id}-{attempt}"
                decision = (
                    evaluate(self.policy, tool="folder_document", capabilities=set(),
                             run_id=execution_run_id)
                    if self.policy and state.get("execution") != "local"
                    else None
                )
                approved = document.pop("approved", False)
                if decision and decision.effect == "require_review" and approved:
                    assert decision.rule_index is not None
                    approved_rule_indexes[document_id] = decision.rule_index
                elif decision and decision.effect == "require_review":
                    self._record_policy_decision(
                        run_id, attempt, execution_run_id, document_id, decision
                    )
                    self._request_approval(run_id, document, execution_run_id, decision)
                    document["status"] = "awaiting_approval"
                    continue
                elif decision and not decision.allowed:
                    self._record_policy_decision(
                        run_id, attempt, execution_run_id, document_id, decision
                    )
                    document["status"] = "failed"
                    document["error"] = {
                        "type": "policy_denied",
                        "message": decision.reason,
                    }
                    continue
                document["attempts"] = attempt
                document["status"] = "queued"
                runnable_ids.append(document_id)
            self._refresh_run_status(state)
            self._save(state)
        if not runnable_ids:
            return
        with self._lock:
            state = self._runs[run_id]
            state.setdefault("started_at", time.time())
            self._save(state)
        thread = threading.Thread(
            target=self._execute,
            args=(run_id, runnable_ids, approved_rule_indexes),
            name=f"folder-task-{run_id}",
            daemon=True,
        )
        self._threads.setdefault(run_id, []).append(thread)
        thread.start()

    def _record_policy_decision(self, run_id: str, attempt: int, execution_run_id: str,
                                document_id: str, decision: Decision) -> None:
        event_store = self._run_dir(run_id) / f".events-{document_id}-{attempt}.sqlite"
        EventLedger(event_store).append(
            execution_run_id,
            "policy.decision",
            0,
            {"task_id": document_id, "decision": decision.to_dict()},
        )

    def _request_approval(self, run_id: str, document: dict[str, Any],
                          execution_run_id: str, decision: Decision) -> None:
        attempt = int(execution_run_id.rsplit("-", 1)[1])
        event_store = self._run_dir(run_id) / f".events-{document['id']}-{attempt}.sqlite"
        item = ApprovalItem(
            item_id=f"folder-{uuid.uuid4().hex}",
            run_id=execution_run_id,
            step_id=document["id"],
            action=f"Send {document['path']} to the configured agent",
            reason=decision.reason,
            artifacts=(ArtifactChange(
                document["path"],
                {"provider_submission": "not approved"},
                {"provider_submission": "send source document for processing"},
            ),),
            run_context={
                "workflow_name": "folder_task",
                "document_id": document["id"],
                "folder_run_id": run_id,
                "ledger_path": str(event_store.resolve()),
            },
        )
        self.inbox.add(item)
        document["approval_id"] = item.item_id
        document["approval_reason"] = decision.reason

    def _approved_policy(self, rule_indexes: list[int]) -> Policy | None:
        if self.policy is None or not rule_indexes:
            return self.policy
        rules = list(self.policy.rules)
        for index in rule_indexes:
            if 0 <= index < len(rules) and rules[index].effect == "require_review":
                rules[index] = replace(rules[index], effect="allow")
        return Policy(tuple(rules), self.policy.max_rules)

    def _document_record(self, state: dict[str, Any], document_id: str) -> dict[str, Any]:
        for document in state["documents"]:
            if document["id"] == document_id:
                return document
        raise KeyError(document_id)

    def _set_document(self, run_id: str, document_id: str, status: str,
                      error: dict[str, Any] | None = None) -> None:
        with self._lock:
            state = self._runs[run_id]
            if state.get("control_status") == "cancelled" and status not in {
                "cancelled", "succeeded"
            }:
                return
            document = self._document_record(state, document_id)
            document["status"] = status
            document["error"] = error
            self._refresh_run_status(state)
            self._save(state)

    def control_run(self, run_id: str, action: str) -> dict[str, Any]:
        """Apply a cooperative control action and persist its audit entry."""
        if action not in {"pause", "resume", "cancel"}:
            raise ValueError("运行控制操作必须是暂停、继续或取消。")
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                raise KeyError(run_id)
            if state.get("execution", "agent") != "agent":
                raise ValueError("本地执行任务不支持运行控制。")
            if state["status"] in {"completed", "failed", "cancelled"}:
                raise ValueError("运行已结束，无法再执行控制操作。")
            control = self._controls.get(run_id)
            if control is None:
                raise ValueError("此运行无法在当前进程中控制。")

            changed = {
                "pause": control.pause,
                "resume": control.resume,
                "cancel": control.cancel,
            }[action]()
            if not changed:
                message = {
                    "pause": "运行当前未处于可暂停状态。",
                    "resume": "运行当前未处于暂停状态。",
                    "cancel": "运行已在取消或无法取消。",
                }[action]
                raise ValueError(message)

            if action == "pause":
                state["control_status"] = "paused"
            elif action == "resume":
                state["control_status"] = "running"
            else:
                state["control_status"] = "cancelled"
                for document in state["documents"]:
                    if document["status"] in {
                        "queued", "paused", "awaiting_answer", "awaiting_approval"
                    }:
                        document["status"] = "cancelled"
                        document["error"] = {"type": "cancelled"}
            self._refresh_run_status(state)
            state.setdefault("control_log", []).append({
                "action": action,
                "status": state["status"],
                "timestamp": time.time(),
            })
            self._save(state)
        return self.get_run(run_id)

    def ask_user(
        self,
        run_id: str,
        document_id: str,
        question: str,
        choices: list[str] | None = None,
        explanation: str = "",
    ) -> str:
        with self._lock:
            state = self._runs[run_id]
            document = self._document_record(state, document_id)
            document_path = document["path"]
        clarification = self.clarifications.create(
            run_id=run_id,
            document_id=document_id,
            document_path=document_path,
            question=question,
            choices=choices,
            explanation=explanation,
        )
        with self._lock:
            document = self._document_record(self._runs[run_id], document_id)
            document.setdefault("clarification_ids", []).append(clarification["id"])
            self._save(self._runs[run_id])
        self._set_document(run_id, document_id, "awaiting_answer")
        while True:
            control = self._controls.get(run_id)
            if control is not None:
                control.checkpoint()
            current = self.clarifications.get(clarification["id"])
            if current["status"] == "answered":
                if control is not None:
                    control.checkpoint()
                self._set_document(run_id, document_id, "running")
                return current["answer"]
            time.sleep(0.2)

    def list_clarifications(self, status: str | None = None) -> list[dict[str, Any]]:
        return self.clarifications.list(status)

    def get_clarification(self, question_id: str) -> dict[str, Any]:
        return self.clarifications.get(question_id)

    def answer_clarification(self, question_id: str, answer: str) -> dict[str, Any]:
        return self.clarifications.answer(question_id, answer)

    @staticmethod
    def _refresh_run_status(state: dict[str, Any]) -> None:
        was_terminal = state.get("status") in {"completed", "failed", "cancelled"}
        statuses = [document["status"] for document in state["documents"]]
        control_status = state.get("control_status")
        active = any(status in {
            "queued", "running", "awaiting_answer", "awaiting_approval"
        } for status in statuses)
        if control_status == "cancelled" and active:
            state["status"] = (
                "cancelling"
                if any(status in {"queued", "running"} for status in statuses)
                else "cancelling"
            )
        elif active and control_status == "paused":
            state["status"] = "paused"
        elif "queued" in statuses or "running" in statuses:
            state["status"] = "running"
        elif "awaiting_answer" in statuses:
            state["status"] = "awaiting_answer"
        elif "awaiting_approval" in statuses:
            state["status"] = "awaiting_approval"
        elif "failed" in statuses:
            state["status"] = "failed"
        elif "cancelled" in statuses:
            state["status"] = "cancelled"
        else:
            state["status"] = "completed"
        if state["status"] in {"completed", "failed", "cancelled"} and (
            not was_terminal or "completed_at" not in state
        ):
            state["completed_at"] = time.time()
            if started_at := state.get("started_at"):
                state["metrics"] = {
                    "elapsed_seconds": max(0.0, state["completed_at"] - started_at)
                }

    def _execute(self, run_id: str, document_ids: list[str],
                 approved_rule_indexes: dict[str, int]) -> None:
        with self._lock:
            state = self._runs[run_id]
            file_task = bool(state.get("file_task"))
            instruction = (self._run_dir(run_id) / "instruction.txt").read_text(encoding="utf-8")
            selected = [copy.deepcopy(self._document_record(state, item)) for item in document_ids]
        if file_task:
            self._execute_file_task(run_id, instruction, selected[0], approved_rule_indexes)
            return
        sources = []
        for document in selected:
            content = (
                self._run_dir(run_id) / "sources" / f"{document['id']}.txt"
            ).read_text(encoding="utf-8")
            sources.append(FolderDocument.create(document["path"], content,
                                                 identity=document["id"]))
        source_by_id = {document.document_id: document for document in sources}

        def execute_document(document: dict[str, Any]) -> tuple[str, dict[str, Any]]:
            document_id = document["id"]
            attempt = document["attempts"]
            try:
                outcome = run_documents(
                    [source_by_id[document_id]],
                    instruction,
                    run_id=f"{run_id}-{document_id}-{attempt}",
                    event_store=self._run_dir(run_id)
                    / f".events-{document_id}-{attempt}.sqlite",
                    policy=self._approved_policy(
                        [approved_rule_indexes[document_id]]
                        if document_id in approved_rule_indexes
                        else []
                    ),
                    ask_user=lambda question, choices, explanation: self.ask_user(
                        run_id, document_id, question, choices, explanation
                    ),
                    status_callback=lambda doc_id, status, error: (
                        self._set_document(run_id, doc_id, status, error)
                        if status == "running"
                        else None
                    ),
                    run_control=self._controls.get(run_id),
                )
                return document_id, outcome["documents"][document_id]
            except Exception as error:
                return document_id, {
                    "status": "failed",
                    "error": {"type": type(error).__name__, "message": str(error)[:500]},
                }

        with ThreadPoolExecutor(max_workers=min(4, len(selected))) as pool:
            futures = [pool.submit(execute_document, document) for document in selected]
            for future in as_completed(futures):
                document_id, result = future.result()
                path = self._run_dir(run_id) / "results" / f"{document_id}.md"
                with self._lock:
                    state = self._runs[run_id]
                    current = self._document_record(state, document_id)
                    if result["status"] == "succeeded":
                        path.write_text(result["text"], encoding="utf-8")
                        current["result_file"] = path.name
                        current["source_step"] = "文档处理"
                        current["status"] = "succeeded"
                        current["error"] = None
                    elif state.get("control_status") == "cancelled":
                        if current["status"] not in {
                            "succeeded", "failed", "cancelled"
                        }:
                            current["status"] = "cancelled"
                            current["error"] = result.get("error") or {
                                "type": "cancelled"
                            }
                    elif result["status"] == "cancelled":
                        current["status"] = "cancelled"
                        current["error"] = result.get("error")
                    else:
                        current["status"] = "failed"
                        current["error"] = result["error"]
                    self._refresh_run_status(state)
                    self._save(state)

    def _execute_file_task(
        self,
        run_id: str,
        instruction: str,
        task: dict[str, Any],
        approved_rule_indexes: dict[str, int],
    ) -> None:
        task_id = task["id"]
        attempt = task["attempts"]
        try:
            if self._runs[run_id]["execution"] == "local":
                self._set_document(run_id, task_id, "running")
                if self._runs[run_id].get("local_task") == "inventory":
                    entries_path = self._run_dir(run_id) / "inputs" / "inventory.json"
                    entries = json.loads(entries_path.read_text(encoding="utf-8"))
                    generated = inventory_artifacts(entries)
                    source_step = "本地文件清单"
                else:
                    attachments = self._read_file_attachments(run_id)
                    generated = combine_csv_files(attachments)
                    source_step = "CSV 本地汇总"
            else:
                attachments = self._read_file_attachments(run_id)
                source = attachment_document(attachments, identity=task_id)
                outcome = run_documents(
                    [source],
                    instruction,
                    run_id=f"{run_id}-{task_id}-{attempt}",
                    event_store=self._run_dir(run_id) / f".events-{task_id}-{attempt}.sqlite",
                    policy=self._approved_policy(
                        [approved_rule_indexes[task_id]] if task_id in approved_rule_indexes else []
                    ),
                    ask_user=lambda question, choices, explanation: self.ask_user(
                        run_id, task_id, question, choices, explanation
                    ),
                    status_callback=lambda _document_id, status, _error: (
                        self._set_document(run_id, task_id, "running")
                        if status == "running"
                        else None
                    ),
                    run_control=self._controls.get(run_id),
                )
                result = outcome["documents"][source.document_id]
                if result["status"] != "succeeded":
                    final_status = (
                        "cancelled" if result["status"] == "cancelled" else "failed"
                    )
                    self._set_document(run_id, task_id, final_status, result.get("error"))
                    return
                generated = _response_artifacts(result["text"])
                source_step = "模型代理输出"
            with self._lock:
                state = self._runs[run_id]
                if state.get("control_status") == "cancelled":
                    self._set_document(run_id, task_id, "cancelled", {"type": "cancelled"})
                    return
                self._store_file_artifacts(run_id, generated, source_step=source_step)
                self._set_document(run_id, task_id, "succeeded")
        except Exception as error:
            self._set_document(
                run_id,
                task_id,
                "failed",
                {"type": type(error).__name__, "message": str(error)[:500]},
            )

    def _read_file_attachments(self, run_id: str) -> list[FileAttachment]:
        run_dir = self._run_dir(run_id)
        with self._lock:
            inputs = copy.deepcopy(self._runs[run_id].get("inputs", []))
        return [
            FileAttachment(
                item["id"],
                item["path"],
                item["media_type"],
                run_dir.joinpath("inputs", *PurePosixPath(item["path"]).parts).read_bytes(),
            )
            for item in inputs
        ]

    def _store_file_artifacts(
        self,
        run_id: str,
        generated: list[GeneratedFile],
        *,
        source_step: str = "未记录",
    ) -> None:
        if self._runs[run_id].get("control_status") == "cancelled":
            return
        records = []
        declarations = {
            item["path"]: item for item in self._runs[run_id].get("declared_artifacts", [])
        }
        for item in generated:
            path = item.path.replace("\\", "/")
            parsed_path = PurePosixPath(path)
            if (
                not path
                or parsed_path.is_absolute()
                or PureWindowsPath(path).drive
                or not parsed_path.parts
                or any(part in {"", ".", ".."} for part in parsed_path.parts)
            ):
                raise ValueError(f"generated artifact path is invalid: {item.path!r}")
            artifact_id = hashlib.sha256(
                path.encode("utf-8") + b"\0" + item.content
            ).hexdigest()[:16]
            (self._run_dir(run_id) / "artifacts" / f"{artifact_id}.blob").write_bytes(
                item.content
            )
            declaration = declarations.get(parsed_path.as_posix())
            artifact_source_step = source_step
            if declaration is not None:
                workspace_file = self._workspace_file(run_id, parsed_path)
                workspace_file.parent.mkdir(parents=True, exist_ok=True)
                workspace_file.write_bytes(item.content)
                declaration.update({
                    "size": len(item.content),
                    "status": "completed",
                    "artifact_id": artifact_id,
                })
                artifact_source_step = (
                    declaration.get("source_step_name") or declaration["source_step"]
                )
            records.append({
                "id": artifact_id,
                "path": parsed_path.as_posix(),
                "media_type": item.media_type,
                "size": len(item.content),
                "status": "completed",
                "source_step": artifact_source_step,
                "created_at": time.time(),
            })
        with self._lock:
            state = self._runs[run_id]
            state["artifacts"] = records
            state.setdefault("declared_artifacts", [])
            self._save(state)

    def retry_document(self, run_id: str, document_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                raise KeyError(run_id)
            document = self._document_record(state, document_id)
            if document["status"] != "failed":
                raise ValueError("only an unsuccessful document can be retried")
            if document.get("error", {}).get("type") in {
                "policy_denied", "approval_rejected", "approval_changes_requested"
            }:
                raise ValueError("policy and approval outcomes require a new folder run")
            document["status"] = "queued"
            document["error"] = None
            self._refresh_run_status(state)
            self._save(state)
        self._launch(run_id, [document_id])
        return self.get_run(run_id)

    def decide_approval(self, run_id: str, document_id: str,
                        decision: str) -> dict[str, Any]:
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                raise KeyError(run_id)
            document = self._document_record(state, document_id)
            if document["status"] != "awaiting_approval" or not document.get("approval_id"):
                raise ValueError("document is not awaiting approval")
            self.inbox.decide(document["approval_id"], decision)
        return self.get_run(run_id)

    def _reconcile_approvals(self, run_id: str) -> None:
        approved_documents = []
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                raise KeyError(run_id)
            for document in state["documents"]:
                if document["status"] != "awaiting_approval":
                    continue
                item = self.inbox.get(document["approval_id"])
                if item.status == "pending":
                    continue
                event_store = item.run_context["ledger_path"]
                ledger = EventLedger(event_store)
                if not any(
                    event.kind == "run_review"
                    and event.payload.get("approval_id") == item.item_id
                    for event in ledger.events(item.run_id)
                ):
                    record_run_review(ledger, item)
                if item.status == "approved":
                    document["approved"] = True
                    document["status"] = "queued"
                    document["error"] = None
                    approved_documents.append(document["id"])
                else:
                    error_type = (
                        "approval_rejected"
                        if item.status == "rejected"
                        else "approval_changes_requested"
                    )
                    document["status"] = "failed"
                    document["error"] = {
                        "type": error_type,
                        "message": item.note or f"Approval was {item.status.replace('_', ' ')}.",
                    }
            self._refresh_run_status(state)
            self._save(state)
        if approved_documents:
            self._launch(run_id, approved_documents)

    def get_run(self, run_id: str) -> dict[str, Any]:
        self._reconcile_approvals(run_id)
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                raise KeyError(run_id)
            result = copy.deepcopy(state)
        result.setdefault("execution", "agent")
        result.setdefault("inputs", [])
        result.setdefault("artifacts", [])
        result.setdefault("declared_artifacts", [])
        for document in result["documents"]:
            document["document_id"] = document["id"]
            if document.get("status") == "succeeded" and document.get("result_file"):
                document.setdefault("source_step", "文档处理")
            document["clarifications"] = [
                self.clarifications.get(question_id)
                for question_id in document.get("clarification_ids", [])
            ]
            document["retryable"] = document["status"] == "failed" and document.get(
                "error", {}
            ).get("type") not in {
                "policy_denied", "approval_rejected", "approval_changes_requested"
            }
            document["result_url"] = (
                f"/api/runs/{run_id}/documents/{document['id']}/result"
                if document["status"] == "succeeded" and document.get("result_file")
                else None
            )
        for artifact in result["artifacts"]:
            if artifact.get("status") == "completed":
                artifact.setdefault(
                    "source_step",
                    "CSV 本地汇总"
                    if result["execution"] == "local"
                    else "模型代理输出",
                )
                artifact["preview_url"] = (
                    f"/api/runs/{run_id}/artifacts/{artifact['id']}/preview"
                )
                artifact["download_url"] = (
                    f"/api/runs/{run_id}/artifacts/{artifact['id']}/download"
                )
        for attachment in result["inputs"]:
            attachment_id = attachment["id"]
            attachment["preview_url"] = (
                f"/api/runs/{run_id}/inputs/{attachment_id}/preview"
            )
            attachment["download_url"] = (
                f"/api/runs/{run_id}/inputs/{attachment_id}/download"
            )
        return result

    def list_runs(self) -> list[dict[str, Any]]:
        with self._lock:
            run_ids = sorted(
                self._runs,
                key=lambda run_id: self._runs[run_id].get("created_at", 0),
                reverse=True,
            )
        return [self.get_run(run_id) for run_id in run_ids]

    def result_text(self, run_id: str, document_id: str) -> tuple[str, str]:
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                raise KeyError(run_id)
            document = copy.deepcopy(self._document_record(state, document_id))
        if document["status"] != "succeeded":
            raise ValueError("document has no completed result")
        result_file = self._run_dir(run_id) / "results" / document["result_file"]
        filename = PurePosixPath(document["path"]).name + ".result.md"
        return result_file.read_text(encoding="utf-8"), filename

    def artifact_content(self, run_id: str, artifact_id: str) -> tuple[bytes, str, str]:
        if not re.fullmatch(r"[a-f0-9]{16}", artifact_id):
            raise KeyError("artifact not found")
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                raise KeyError(run_id)
            artifact = next(
                (item.copy() for item in state.get("artifacts", []) if item["id"] == artifact_id),
                None,
            )
        if artifact is None or artifact.get("status") != "completed":
            raise KeyError("completed artifact not found")
        content = (self._run_dir(run_id) / "artifacts" / f"{artifact_id}.blob").read_bytes()
        return content, PurePosixPath(artifact["path"]).name, artifact["media_type"]

    def attachment_content(self, run_id: str, attachment_id: str) -> tuple[bytes, str, str]:
        if not re.fullmatch(r"[a-f0-9]{16}", run_id) or not re.fullmatch(
            r"[a-f0-9]{16}", attachment_id
        ):
            raise KeyError("attachment not found")
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                raise KeyError("attachment not found")
            attachment = next(
                (item.copy() for item in state.get("inputs", []) if item["id"] == attachment_id),
                None,
            )
        if attachment is None:
            raise KeyError("attachment not found")
        path = PurePosixPath(attachment["path"])
        if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
            raise ValueError("attachment path is invalid")
        content = (self._run_dir(run_id) / "inputs" / Path(*path.parts)).read_bytes()
        return content, path.name, attachment["media_type"]

    def artifacts_zip(self, run_id: str, artifact_ids: list[str] | None = None) -> bytes:
        state = self.get_run(run_id)
        available = {
            item["id"]: item
            for item in state.get("artifacts", [])
            if item.get("status") == "completed"
        }
        if artifact_ids is not None and (
            not isinstance(artifact_ids, list)
            or not all(isinstance(identity, str) for identity in artifact_ids)
        ):
            raise ValueError("artifact_ids must be a list of artifact IDs")
        selected_ids = (
            list(available) if artifact_ids is None else list(dict.fromkeys(artifact_ids))
        )
        if not selected_ids:
            raise ValueError("select at least one completed artifact")
        if any(
            not isinstance(identity, str) or identity not in available
            for identity in selected_ids
        ):
            raise KeyError("one or more selected artifacts are not available for this run")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for identity in selected_ids:
                artifact = available[identity]
                content, _, _ = self.artifact_content(run_id, identity)
                path = PurePosixPath(artifact["path"])
                if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
                    raise ValueError("artifact path is invalid")
                archive.writestr(path.as_posix(), content)
        return buffer.getvalue()

    def reusable_source(self, run_id: str, document_id: str) -> dict[str, str]:
        """Return the request inputs for a successful document run."""
        if not re.fullmatch(r"[a-f0-9]{16}", run_id) or not re.fullmatch(
            r"[a-f0-9]{16}", document_id
        ):
            raise KeyError("run or document not found")
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                raise KeyError(run_id)
            document = copy.deepcopy(self._document_record(state, document_id))
        if document["status"] != "succeeded":
            raise ValueError("only a successful document can become a reusable task")
        run_dir = self._run_dir(run_id)
        return {
            "instruction": (run_dir / "instruction.txt").read_text(encoding="utf-8"),
            "path": document["path"],
            "content": (run_dir / "sources" / f"{document_id}.txt").read_text(encoding="utf-8"),
        }

    def results_zip(self, run_id: str) -> bytes:
        state = self.get_run(run_id)
        if state.get("file_task"):
            return self.artifacts_zip(run_id)
        buffer = io.BytesIO()
        manifest = []
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for document in state["documents"]:
                item = {
                    "source": document["path"],
                    "status": document["status"],
                }
                if document["status"] == "succeeded":
                    content, _ = self.result_text(run_id, document["id"])
                    result_path = PurePosixPath("results", document["path"] + ".result.md")
                    archive.writestr(result_path.as_posix(), content)
                    item["result"] = result_path.as_posix()
                elif document.get("error"):
                    item["error"] = document["error"]
                manifest.append(item)
            archive.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
        return buffer.getvalue()

    def wait(self, run_id: str, timeout: float | None = None) -> None:
        for thread in self._threads.get(run_id, []):
            thread.join(timeout=timeout)
