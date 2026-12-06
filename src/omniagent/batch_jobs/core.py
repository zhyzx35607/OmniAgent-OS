"""Preview CSV inputs, persist row status, and dispatch each row as a real task."""

from __future__ import annotations

import csv
import io
import json
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..task_recipes import TaskRecipeStore, submit_recipe


class BatchJobService:
    """Small JSON-backed batch service shared by the CLI and local task page."""

    def __init__(self, data_dir: str | Path):
        self.root = Path(data_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.recipe_store = TaskRecipeStore(self.root / "task-recipes")
        self.batch_dir = self.root / "batch-jobs"
        self.batch_dir.mkdir(parents=True, exist_ok=True)
        self.trace_path = self.root / "task-recipe-traces.sqlite"
        self.scheduler_path = self.root / "task-recipe-scheduler.sqlite"
        self.artifacts_path = self.root / "task-recipe-artifacts"
        self._lock = threading.RLock()
        self._dispatch_lock = threading.Lock()
        self._threads: dict[str, threading.Thread] = {}

    def workflows(self) -> list[dict[str, Any]]:
        return [
            {
                "id": recipe.id,
                "name": recipe.name,
                "description": recipe.description,
                "fields": [field.to_dict() for field in recipe.fields],
            }
            for recipe in self.recipe_store.list()
        ]

    def preview(
        self,
        recipe_id: str,
        csv_text: str,
        mapping: dict[str, str] | None = None,
        id_column: str | None = None,
    ) -> dict[str, Any]:
        recipe = self.recipe_store.get(recipe_id)
        columns, rows = _read_csv(csv_text)
        selected = _mapping(recipe, columns, mapping or {}, require_required=False)
        if id_column and id_column not in columns:
            raise ValueError(f"CSV 中没有原始行标识列：{id_column}")
        return {
            "recipe": {"id": recipe.id, "name": recipe.name},
            "fields": [field.to_dict() for field in recipe.fields],
            "columns": columns,
            "mapping": selected,
            "id_column": id_column,
            "row_count": len(rows),
            "rows": [
                {"row_number": index + 2, "values": row}
                for index, row in enumerate(rows[:10])
            ],
        }

    def create(
        self,
        recipe_id: str,
        csv_text: str,
        mapping: dict[str, str],
        *,
        id_column: str | None = None,
        source_name: str = "导入的 CSV",
    ) -> dict[str, Any]:
        recipe = self.recipe_store.get(recipe_id)
        columns, values = _read_csv(csv_text)
        selected_mapping = _mapping(recipe, columns, mapping, require_required=True)
        if id_column and id_column not in columns:
            raise ValueError(f"CSV 中没有原始行标识列：{id_column}")
        if not values:
            raise ValueError("CSV 中没有可启动的任务行")
        batch_id = uuid.uuid4().hex
        batch = {
            "id": batch_id,
            "workflow_id": recipe.id,
            "workflow_name": recipe.name,
            "source_name": source_name,
            "created_at": _now(),
            "status": "waiting",
            "provider": "local-text",
            "mapping": selected_mapping,
            "id_column": id_column,
            "dispatch_stopped": False,
            "rows": [
                {
                    "row_number": index + 2,
                    "row_id": row[id_column] if id_column else str(index + 2),
                    "original": row,
                    "status": "waiting",
                    "task_id": None,
                    "task_url": None,
                    "result_url": None,
                    "error": None,
                }
                for index, row in enumerate(values)
            ],
        }
        with self._lock:
            self._save(batch)
        return batch

    def get(self, batch_id: str) -> dict[str, Any]:
        with self._lock:
            return self._load(batch_id)

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._load(path.stem) for path in sorted(self.batch_dir.glob("*.json"))]

    def start(self, batch_id: str, provider: str = "local-text") -> dict[str, Any]:
        with self._lock:
            batch = self._load(batch_id)
            if batch["status"] != "waiting":
                raise ValueError("只有等待中的批次可以启动")
            batch["provider"] = provider
            batch["status"] = "running"
            batch["started_at"] = _now()
            self._save(batch)
            thread = threading.Thread(
                target=self._dispatch, args=(batch_id,), name=f"batch-{batch_id[:8]}", daemon=True
            )
            self._threads[batch_id] = thread
            thread.start()
            return batch

    def run(self, batch_id: str, provider: str = "local-text") -> dict[str, Any]:
        with self._lock:
            batch = self._load(batch_id)
            if batch["status"] != "waiting":
                raise ValueError("只有等待中的批次可以启动")
            batch["provider"] = provider
            batch["status"] = "running"
            batch["started_at"] = _now()
            self._save(batch)
        self._dispatch(batch_id)
        return self.get(batch_id)

    def stop(self, batch_id: str) -> dict[str, Any]:
        with self._lock:
            batch = self._load(batch_id)
            if batch["status"] not in {"waiting", "running"}:
                return batch
            batch["dispatch_stopped"] = True
            for row in batch["rows"]:
                if row["status"] == "waiting":
                    row["status"] = "stopped"
            if batch["status"] == "waiting":
                batch["status"] = "stopped"
                batch["finished_at"] = _now()
            self._save(batch)
            return batch

    def export_csv(self, batch_id: str) -> str:
        batch = self.get(batch_id)
        output = io.StringIO(newline="")
        writer = csv.DictWriter(
            output, fieldnames=["原始行标识", "状态", "任务链接"], lineterminator="\n"
        )
        writer.writeheader()
        for row in batch["rows"]:
            writer.writerow(
                {
                    "原始行标识": row["row_id"],
                    "状态": row["status"],
                    "任务链接": row.get("task_url") or "",
                }
            )
        return output.getvalue()

    def wait(self, batch_id: str, timeout: float | None = None) -> dict[str, Any]:
        with self._lock:
            thread = self._threads.get(batch_id)
        if thread:
            thread.join(timeout)
        return self.get(batch_id)

    def _dispatch(self, batch_id: str) -> None:
        try:
            with self._dispatch_lock:
                self._dispatch_rows(batch_id)
        finally:
            with self._lock:
                self._threads.pop(batch_id, None)

    def _dispatch_rows(self, batch_id: str) -> None:
        while True:
            with self._lock:
                batch = self._load(batch_id)
                if batch["dispatch_stopped"]:
                    for row in batch["rows"]:
                        if row["status"] == "waiting":
                            row["status"] = "stopped"
                    self._finish(batch)
                    self._save(batch)
                    return
                row = next((item for item in batch["rows"] if item["status"] == "waiting"), None)
                if row is None:
                    self._finish(batch)
                    self._save(batch)
                    return
                row["status"] = "running"
                row["task_id"] = uuid.uuid4().hex
                row["task_url"] = f"/api/runs/{row['task_id']}"
                row["result_url"] = (
                    f"/api/task-recipes/{batch['workflow_id']}/runs/"
                    f"{row['task_id']}/artifact"
                )
                self._save(batch)

            recipe = None
            try:
                recipe = self.recipe_store.get(batch["workflow_id"])
                values = {
                    field: row["original"][column]
                    for field, column in batch["mapping"].items()
                }
                result = submit_recipe(
                    recipe,
                    values,
                    trace_path=self.trace_path,
                    scheduler_path=self.scheduler_path,
                    artifacts_path=self.artifacts_path,
                    approved=True,
                    provider=batch["provider"],
                    run_id=row["task_id"],
                )
                if result.get("status") != "completed":
                    raise RuntimeError(f"任务未完成：{result.get('status', '未知状态')}")
                row_update = {
                    "status": "completed",
                    "result_url": (
                        f"/api/task-recipes/{recipe.id}/runs/{row['task_id']}/artifact"
                    ),
                    "error": None,
                }
            except Exception as error:
                row_update = {
                    "status": "failed",
                    "error": {"type": type(error).__name__, "message": str(error)},
                }
            if recipe is not None:
                self.recipe_store.record_run(
                    recipe.id, {"run_id": row["task_id"], "status": row_update["status"]}
                )

            with self._lock:
                current = self._load(batch_id)
                target = next(item for item in current["rows"] if item["task_id"] == row["task_id"])
                target.update(row_update)
                self._save(current)

    def _finish(self, batch: dict[str, Any]) -> None:
        statuses = {row["status"] for row in batch["rows"]}
        if "waiting" in statuses or "running" in statuses:
            batch["status"] = "running"
            return
        if batch["dispatch_stopped"]:
            batch["status"] = "stopped"
        elif statuses == {"completed"}:
            batch["status"] = "completed"
        else:
            batch["status"] = "completed_with_errors"
        batch["finished_at"] = _now()

    def _path(self, batch_id: str) -> Path:
        if not batch_id.isalnum() or len(batch_id) != 32:
            raise ValueError("批次编号无效")
        return self.batch_dir / f"{batch_id}.json"

    def _load(self, batch_id: str) -> dict[str, Any]:
        return json.loads(self._path(batch_id).read_text(encoding="utf-8"))

    def _save(self, batch: dict[str, Any]) -> None:
        path = self._path(batch["id"])
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        temporary.write_text(
            json.dumps(batch, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)


def _read_csv(text: str) -> tuple[list[str], list[dict[str, str]]]:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("CSV 内容不能为空")
    text = text.removeprefix("\ufeff")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames or any(not name for name in reader.fieldnames):
        raise ValueError("CSV 必须包含非空列名")
    if len(reader.fieldnames) != len(set(reader.fieldnames)):
        raise ValueError("CSV 列名不能重复")
    rows = []
    for line_number, row in enumerate(reader, start=2):
        if None in row:
            raise ValueError(f"CSV 第 {line_number} 行的列数与表头不一致")
        rows.append({name: value or "" for name, value in row.items()})
    return list(reader.fieldnames), rows


def _mapping(
    recipe: Any,
    columns: list[str],
    selected: dict[str, str],
    *,
    require_required: bool,
) -> dict[str, str]:
    known_fields = {field.name for field in recipe.fields}
    if unknown := set(selected) - known_fields:
        raise ValueError(f"工作流没有这些输入字段：{', '.join(sorted(unknown))}")
    result = dict(selected)
    for field in recipe.fields:
        result.setdefault(field.name, field.name if field.name in columns else "")
    unknown_columns = {column for column in result.values() if column and column not in columns}
    if unknown_columns:
        raise ValueError(f"CSV 没有这些列：{', '.join(sorted(unknown_columns))}")
    missing = [
        field.name for field in recipe.fields
        if field.required and not result.get(field.name)
    ]
    if missing and require_required:
        raise ValueError(f"请为必填工作流输入选择 CSV 列：{', '.join(missing)}")
    return {key: value for key, value in result.items() if value}


def _now() -> str:
    return datetime.now(UTC).isoformat()


__all__ = ["BatchJobService"]
