"""In-process web runs with local source and result persistence."""

from __future__ import annotations

import copy
import io
import json
import re
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

from ..approval_inbox import ApprovalItem, ArtifactChange, Inbox, record_run_review
from ..clarifications import ClarificationStore
from ..policy import Decision, Policy, evaluate
from ..trace import EventLedger
from .runner import FolderDocument, normalize_documents, run_documents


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
        self._load_runs()

    def _load_runs(self) -> None:
        for state_path in sorted((self.root / "runs").glob("*/state.json")):
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(state, dict) and isinstance(state.get("run_id"), str):
                for document in state.get("documents", []):
                    if document.get("status") in {"queued", "running"}:
                        document["status"] = "failed"
                        document["error"] = {
                            "type": "interrupted",
                            "message": "Restart the run to retry.",
                        }
                self._runs[state["run_id"]] = state

    def _run_dir(self, run_id: str) -> Path:
        return self.root / "runs" / run_id

    def _save(self, state: dict[str, Any]) -> None:
        state_path = self._run_dir(state["run_id"]) / "state.json"
        temporary = state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
        temporary.replace(state_path)

    def start_run(self, instruction: str, documents: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("instruction must not be empty")
        normalized = normalize_documents(documents)
        run_id = uuid.uuid4().hex[:16]
        run_dir = self._run_dir(run_id)
        (run_dir / "sources").mkdir(parents=True)
        (run_dir / "results").mkdir()
        (run_dir / "instruction.txt").write_text(instruction, encoding="utf-8")
        state = {
            "schema_version": 1,
            "run_id": run_id,
            "status": "queued",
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
            self._save(state)
        self._launch(run_id, [document.document_id for document in normalized])
        return self.get_run(run_id)

    def _launch(self, run_id: str, document_ids: list[str]) -> None:
        runnable_ids = []
        approved_rule_indexes = {}
        with self._lock:
            state = self._runs[run_id]
            for document_id in document_ids:
                document = self._document_record(state, document_id)
                attempt = document["attempts"] + 1
                execution_run_id = f"{run_id}-{document_id}-{attempt}"
                decision = (
                    evaluate(self.policy, tool="folder_document", capabilities=set(),
                             run_id=execution_run_id)
                    if self.policy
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
            document = self._document_record(state, document_id)
            document["status"] = status
            document["error"] = error
            self._refresh_run_status(state)
            self._save(state)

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
            current = self.clarifications.get(clarification["id"])
            if current["status"] == "answered":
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
        statuses = [document["status"] for document in state["documents"]]
        if any(status in {"queued", "running"} for status in statuses):
            state["status"] = "running"
        elif "awaiting_answer" in statuses:
            state["status"] = "awaiting_answer"
        elif "awaiting_approval" in statuses:
            state["status"] = "awaiting_approval"
        elif any(status == "failed" for status in statuses):
            state["status"] = "failed"
        else:
            state["status"] = "completed"

    def _execute(self, run_id: str, document_ids: list[str],
                 approved_rule_indexes: dict[str, int]) -> None:
        with self._lock:
            state = self._runs[run_id]
            instruction = (self._run_dir(run_id) / "instruction.txt").read_text(encoding="utf-8")
            selected = [copy.deepcopy(self._document_record(state, item)) for item in document_ids]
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
                )
                return document_id, outcome["documents"][document_id]
            except Exception as error:
                return document_id, {
                    "status": "failed",
                    "error": {"type": type(error).__name__, "message": str(error)[:500]},
                }

        with ThreadPoolExecutor(max_workers=min(4, len(selected))) as pool:
            outcomes = list(pool.map(execute_document, selected))
        for document_id, result in outcomes:
            document = self._document_record(self._runs[run_id], document_id)
            if result["status"] == "succeeded":
                path = self._run_dir(run_id) / "results" / f"{document_id}.md"
                path.write_text(result["text"], encoding="utf-8")
                with self._lock:
                    current = self._document_record(self._runs[run_id], document_id)
                    current["result_file"] = path.name
                self._set_document(run_id, document_id, "succeeded")
            else:
                self._set_document(run_id, document_id, "failed", result["error"])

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
        for document in result["documents"]:
            document["document_id"] = document["id"]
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
                if document["status"] == "succeeded"
                else None
            )
        return result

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
