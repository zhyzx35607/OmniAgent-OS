"""In-process web runs with local source and result persistence."""

from __future__ import annotations

import copy
import io
import json
import threading
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from ..policy import Policy
from .runner import FolderDocument, normalize_documents, run_documents


class FolderTaskManager:
    def __init__(self, data_dir: str | Path, *, policy: Policy | None = None):
        self.root = Path(data_dir).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.policy = policy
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
        with self._lock:
            state = self._runs[run_id]
            for document_id in document_ids:
                self._document_record(state, document_id)["attempts"] += 1
            self._save(state)
        thread = threading.Thread(
            target=self._execute,
            args=(run_id, document_ids),
            name=f"folder-task-{run_id}",
            daemon=True,
        )
        self._threads.setdefault(run_id, []).append(thread)
        thread.start()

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

    @staticmethod
    def _refresh_run_status(state: dict[str, Any]) -> None:
        statuses = [document["status"] for document in state["documents"]]
        if any(status in {"queued", "running"} for status in statuses):
            state["status"] = "running"
        elif any(status == "failed" for status in statuses):
            state["status"] = "failed"
        else:
            state["status"] = "completed"

    def _execute(self, run_id: str, document_ids: list[str]) -> None:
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
        attempts = max((document["attempts"] for document in selected), default=1)
        event_store = self._run_dir(run_id) / f".events-{attempts}.sqlite"
        try:
            outcome = run_documents(
                sources,
                instruction,
                run_id=f"{run_id}-{attempts}",
                event_store=event_store,
                policy=self.policy,
                status_callback=lambda doc_id, status, error: (
                    self._set_document(run_id, doc_id, status, error)
                    if status == "running"
                    else None
                ),
            )
        except Exception as error:
            failure = {"type": type(error).__name__, "message": str(error)[:500]}
            for document in selected:
                self._set_document(run_id, document["id"], "failed", failure)
            return
        for document in selected:
            document_id = document["id"]
            result = outcome["documents"][document_id]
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
            document["status"] = "queued"
            document["error"] = None
            self._refresh_run_status(state)
            self._save(state)
        self._launch(run_id, [document_id])
        return self.get_run(run_id)

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                raise KeyError(run_id)
            result = copy.deepcopy(state)
        for document in result["documents"]:
            document["document_id"] = document["id"]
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
