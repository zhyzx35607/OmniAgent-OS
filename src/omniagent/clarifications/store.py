"""Small file-backed store for questions that pause running tasks."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class ClarificationStore:
    def __init__(self, directory: str | Path):
        self.root = Path(directory)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _path(self, question_id: str) -> Path:
        if not isinstance(question_id, str) or not question_id or any(
            character not in "0123456789abcdef" for character in question_id
        ):
            raise KeyError(question_id)
        return self.root / f"{question_id}.json"

    def _write(self, record: dict[str, Any]) -> None:
        path = self._path(record["id"])
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)

    def create(
        self,
        *,
        run_id: str,
        document_id: str,
        document_path: str,
        question: str,
        choices: list[str] | None = None,
        explanation: str = "",
    ) -> dict[str, Any]:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("question must not be empty")
        if not isinstance(explanation, str):
            raise ValueError("explanation must be text")
        if choices is not None and (
            not isinstance(choices, list)
            or any(not isinstance(choice, str) or not choice.strip() for choice in choices)
        ):
            raise ValueError("choices must be a list of non-empty strings")
        record = {
            "id": uuid.uuid4().hex,
            "run_id": run_id,
            "document_id": document_id,
            "document_path": document_path,
            "question": question.strip(),
            "explanation": explanation.strip(),
            "choices": [choice.strip() for choice in choices] if choices else [],
            "status": "pending",
            "answer": None,
            "created_at": datetime.now(UTC).isoformat(),
            "answered_at": None,
        }
        with self._lock:
            self._write(record)
        return record

    def get(self, question_id: str) -> dict[str, Any]:
        path = self._path(question_id)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise KeyError(question_id) from error
        if not isinstance(record, dict) or record.get("id") != question_id:
            raise KeyError(question_id)
        return record

    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            records = []
            for path in sorted(self.root.glob("*.json")):
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(record, dict) and (status is None or record.get("status") == status):
                    records.append(record)
        return records

    def answer(self, question_id: str, answer: str) -> dict[str, Any]:
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("answer must not be empty")
        with self._lock:
            record = self.get(question_id)
            if record.get("status") != "pending":
                raise ValueError("question has already been answered")
            record["answer"] = answer.strip()
            record["status"] = "answered"
            record["answered_at"] = datetime.now(UTC).isoformat()
            self._write(record)
        return record
