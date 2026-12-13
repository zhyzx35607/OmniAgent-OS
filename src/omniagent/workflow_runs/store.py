"""Durable JSON storage for workflow execution records."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_TERMINAL_STATUSES = {"completed", "failed", "succeeded", "cancelled", "canceled"}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _step_summaries(steps: Any, field: str) -> dict[str, Any]:
    if isinstance(steps, Mapping):
        items = steps.items()
    elif isinstance(steps, list):
        items = (
            (step.get("step_id"), step)
            for step in steps
            if isinstance(step, Mapping)
        )
    else:
        return {}

    summary = {}
    for step_id, step in items:
        if not isinstance(step_id, str) or not isinstance(step, Mapping):
            continue
        value = step.get(field)
        if value is None and field == "input":
            value = step.get("parameters", step.get("params"))
        if value is not None:
            summary[step_id] = value
    return summary


def _summary(record: dict[str, Any], summary_key: str, source_keys: tuple[str, ...],
             step_field: str) -> Any:
    if summary_key in record:
        return record[summary_key]
    for key in source_keys:
        if key in record:
            return record[key]
    return _step_summaries(record.get("steps"), step_field)


class WorkflowRunStore:
    """Persist workflow runs as atomically replaced, workflow-scoped JSON files."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser()
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """Save and return a run record, retaining lifecycle timestamps on updates."""
        if not isinstance(record, Mapping):
            raise ValueError("workflow run record must be an object")
        saved = dict(record)
        workflow_id = saved.get("workflow_id")
        run_id = saved.get("run_id")
        self._validate_id(workflow_id, "workflow_id")
        self._validate_id(run_id, "run_id")
        status = saved.get("status")
        if not isinstance(status, str) or not status.strip():
            raise ValueError("workflow run status must be a non-empty string")

        path = self._path(workflow_id, run_id)
        previous = self._read(path) if path.is_file() else None
        now = _now()
        saved["created_at"] = (
            previous.get("created_at") if previous is not None else saved.get("created_at", now)
        )
        saved["started_at"] = saved.get("started_at") or (
            previous.get("started_at") if previous is not None else None
        ) or now
        saved["completed_at"] = saved.get("completed_at")
        if status in _TERMINAL_STATUSES and not saved["completed_at"]:
            saved["completed_at"] = now
        saved["updated_at"] = now
        saved["input_summary"] = _summary(
            saved, "input_summary", ("inputs", "input"), "input"
        )
        saved["output_summary"] = _summary(
            saved, "output_summary", ("outputs", "output"), "output"
        )

        try:
            payload = json.dumps(
                saved, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False
            ) + "\n"
        except (TypeError, ValueError) as error:
            raise ValueError("workflow run record must contain finite JSON data") from error
        path.parent.mkdir(parents=True, exist_ok=True)
        self._write(path, payload)
        return saved

    def get(self, workflow_id: str, run_id: str) -> dict[str, Any]:
        path = self._path(workflow_id, run_id)
        try:
            record = self._read(path)
        except FileNotFoundError as error:
            raise KeyError(run_id) from error
        if record.get("workflow_id") != workflow_id or record.get("run_id") != run_id:
            raise ValueError("workflow run identity does not match its storage path")
        return record

    def list(
        self, workflow_id: str, status: str | None = None
    ) -> list[dict[str, Any]]:
        self._validate_id(workflow_id, "workflow_id")
        if status is not None and (not isinstance(status, str) or not status.strip()):
            raise ValueError("status must be a non-empty string")
        directory = self.root / workflow_id
        if not directory.is_dir():
            return []
        records = []
        for path in directory.glob("*.json"):
            try:
                record = self._read(path)
                run_id = path.stem
                self._validate_id(run_id, "run_id")
                if record.get("workflow_id") != workflow_id or record.get("run_id") != run_id:
                    continue
                if status is None or record.get("status") == status:
                    records.append(record)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
        return sorted(
            records,
            key=lambda item: (
                item.get("started_at") if isinstance(item.get("started_at"), str) else "",
                item["run_id"],
            ),
            reverse=True,
        )

    def _path(self, workflow_id: str, run_id: str) -> Path:
        self._validate_id(workflow_id, "workflow_id")
        self._validate_id(run_id, "run_id")
        return self.root / workflow_id / f"{run_id}.json"

    @staticmethod
    def _validate_id(value: Any, name: str) -> None:
        if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
            raise ValueError(f"{name} must be a 1-128 character safe identifier")

    @staticmethod
    def _read(path: Path) -> dict[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ValueError("workflow run record contains invalid JSON") from error
        if not isinstance(value, dict):
            raise ValueError("workflow run record must be a JSON object")
        return value

    @staticmethod
    def _write(path: Path, payload: str) -> None:
        descriptor, temporary = tempfile.mkstemp(prefix=f".{path.stem}.", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(temporary).unlink(missing_ok=True)


__all__ = ["WorkflowRunStore"]
