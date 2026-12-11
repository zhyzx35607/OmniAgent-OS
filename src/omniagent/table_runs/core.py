"""Run CSV rows through saved workflows and retain each real run."""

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

_TEXT_OUTPUT_FIELD = "输出"
_TERMINAL_STATUSES = {"completed", "failed", "stopped"}


class TableRunService:
    """Persist table batches while submitting every row to the normal recipe runner."""

    def __init__(self, data_dir: str | Path):
        self.root = Path(data_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.recipe_store = TaskRecipeStore(self.root / "task-recipes")
        self.batch_dir = self.root / "table-runs"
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
        workflow_id: str,
        csv_text: str,
        mapping: dict[str, str] | None = None,
        id_column: str | None = None,
    ) -> dict[str, Any]:
        recipe = self.recipe_store.get(workflow_id)
        columns, rows = _read_csv(csv_text)
        selected = _mapping(recipe, columns, mapping or {}, require_required=False)
        if id_column and id_column not in columns:
            raise ValueError(f"CSV 中没有原始行标识列：{id_column}")
        return {
            "workflow": {"id": recipe.id, "name": recipe.name},
            "fields": [field.to_dict() for field in recipe.fields],
            "columns": columns,
            "mapping": selected,
            "id_column": id_column,
            "row_count": len(rows),
            "rows": [
                {
                    "row_number": index + 2,
                    "row_id": row[id_column] if id_column else str(index + 2),
                    "values": row,
                }
                for index, row in enumerate(rows[:10])
            ],
        }

    def trial(
        self,
        workflow_id: str,
        csv_text: str,
        mapping: dict[str, str],
        row_numbers: list[int],
        *,
        id_column: str | None = None,
        provider: str = "local-text",
    ) -> dict[str, Any]:
        """Run selected CSV rows without creating a table batch."""
        recipe = self.recipe_store.get(workflow_id)
        columns, values = _read_csv(csv_text)
        selected_mapping = _mapping(recipe, columns, mapping, require_required=True)
        _validate_id_column(columns, id_column)
        indexes = _selected_row_indexes(row_numbers, len(values))
        rows = [
            self._execute_row(
                recipe.id,
                values[index],
                selected_mapping,
                str(values[index][id_column]) if id_column else str(index + 2),
                index + 2,
                provider,
            )
            for index in indexes
        ]
        return {
            "workflow_id": recipe.id,
            "workflow_name": recipe.name,
            "status": (
                "completed"
                if all(row["status"] == "completed" for row in rows)
                else "completed_with_errors"
            ),
            "output_fields": _union_output_fields(rows),
            "rows": rows,
        }

    def create(
        self,
        workflow_id: str,
        csv_text: str,
        mapping: dict[str, str],
        *,
        id_column: str | None = None,
        source_name: str = "导入的 CSV",
    ) -> dict[str, Any]:
        recipe = self.recipe_store.get(workflow_id)
        columns, values = _read_csv(csv_text)
        selected_mapping = _mapping(recipe, columns, mapping, require_required=True)
        _validate_id_column(columns, id_column)
        if not values:
            raise ValueError("CSV 中没有可运行的记录")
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
            "columns": columns,
            "id_column": id_column,
            "rows": [
                {
                    "row_number": index + 2,
                    "row_id": row[id_column] if id_column else str(index + 2),
                    "original": row,
                    "status": "waiting",
                    "run_id": None,
                    "task_url": None,
                    "result_url": None,
                    "output": None,
                    "outputs": {},
                    "error": None,
                    "attempts": [],
                }
                for index, row in enumerate(values)
            ],
            "output_fields": [],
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
                raise ValueError("只有等待中的表格任务可以启动")
            batch["provider"] = provider
            batch["status"] = "running"
            batch["started_at"] = _now()
            self._save(batch)
            thread = threading.Thread(
                target=self._dispatch,
                args=(batch_id,),
                name=f"table-run-{batch_id[:8]}",
                daemon=True,
            )
            self._threads[batch_id] = thread
            thread.start()
            return batch

    def retry(
        self,
        batch_id: str,
        row_numbers: list[int] | None = None,
        *,
        row_updates: dict[int | str, dict[str, str]] | None = None,
        provider: str = "local-text",
    ) -> dict[str, Any]:
        with self._lock:
            batch = self._load(batch_id)
            if batch["status"] == "running":
                raise ValueError("表格任务运行期间不能重试")
            updates = _normalize_row_updates(row_updates or {}, batch["columns"])
            if batch["id_column"] and any(
                batch["id_column"] in values for values in updates.values()
            ):
                raise ValueError("重试不能修改原始行标识列")
            selected = (
                set(row_numbers)
                if row_numbers is not None
                else {
                    row["row_number"]
                    for row in batch["rows"]
                    if row["status"] in {"failed", "stopped"}
                }
            )
            if not selected:
                raise ValueError("请选择未成功的记录重试")
            known_rows = {row["row_number"]: row for row in batch["rows"]}
            unknown = selected - known_rows.keys()
            if unknown:
                raise ValueError(f"表格中没有这些行号：{', '.join(map(str, sorted(unknown)))}")
            if set(updates) - selected:
                raise ValueError("输入修正只能用于本次选择的重试行")
            for row_number in selected:
                row = known_rows[row_number]
                if row["status"] not in {"failed", "stopped"}:
                    raise ValueError(f"第 {row_number} 行已成功或仍在等待，不能重试")
                if row_number in updates:
                    row["original"].update(updates[row_number])
                row["status"] = "waiting"
                row["error"] = None
            batch["provider"] = provider
            batch["status"] = "running"
            batch["dispatch_stopped"] = False
            batch["started_at"] = _now()
            self._save(batch)
            thread = threading.Thread(
                target=self._dispatch,
                args=(batch_id,),
                name=f"table-retry-{batch_id[:8]}",
                daemon=True,
            )
            self._threads[batch_id] = thread
            thread.start()
            return batch

    def output_fields(self, batch_id: str) -> list[str]:
        return self.get(batch_id)["output_fields"]

    def export_csv(self, batch_id: str, fields: list[str] | None = None) -> str:
        batch = self.get(batch_id)
        selected = list(batch["output_fields"] if fields is None else fields)
        if len(selected) != len(set(selected)):
            raise ValueError("导出字段不能重复")
        unknown = set(selected) - set(batch["output_fields"])
        if unknown:
            raise ValueError(f"没有这些工作流输出字段：{', '.join(sorted(unknown))}")
        input_columns = list(batch.get("columns") or _input_columns(batch["rows"]))
        used_columns: set[str] = set()
        input_headers = [
            _export_column(column, used_columns, "输入：")
            for column in input_columns
        ]
        metadata_columns = ["原始行标识", "运行编号", "运行链接", "运行状态"]
        metadata_headers = [
            _export_column(column, used_columns, "运行：")
            for column in metadata_columns
        ]
        output_headers = [
            _export_column(field, used_columns, "结果：")
            for field in selected
        ]
        output = io.StringIO(newline="")
        columns = [*input_headers, *metadata_headers, *output_headers]
        writer = csv.DictWriter(output, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        for row in batch["rows"]:
            original = row.get("original", {})
            record = {
                **{
                    header: original.get(column, "")
                    for column, header in zip(input_columns, input_headers, strict=False)
                },
                **dict(
                    zip(
                        metadata_headers,
                        (
                            row.get("row_id", row.get("row_number", "")),
                            row.get("run_id") or "",
                            row.get("task_url") or "",
                            row.get("status", ""),
                        ),
                        strict=False,
                    )
                ),
                **{
                    header: row.get("outputs", {}).get(field, "")
                    for field, header in zip(selected, output_headers, strict=False)
                },
            }
            writer.writerow(record)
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
                row = next((item for item in batch["rows"] if item["status"] == "waiting"), None)
                if row is None:
                    self._finish(batch)
                    self._save(batch)
                    return
                run_id = uuid.uuid4().hex
                attempt = {
                    "run_id": run_id,
                    "row_id": row["row_id"],
                    "status": "running",
                    "task_url": f"/api/runs/{run_id}",
                    "result_url": None,
                    "output": None,
                    "outputs": {},
                    "error": None,
                }
                row["status"] = "running"
                row["run_id"] = run_id
                row["task_url"] = attempt["task_url"]
                row["result_url"] = None
                row["output"] = None
                row["outputs"] = {}
                row["error"] = None
                row["attempts"].append(attempt)
                self._save(batch)
                original = dict(row["original"])
                mapping = dict(batch["mapping"])
                provider = batch["provider"]
                recipe_id = batch["workflow_id"]
                row_number = row["row_number"]
                row_id = row["row_id"]

            result = self._execute_row(
                recipe_id, original, mapping, row_id, row_number, provider, run_id=run_id
            )
            with self._lock:
                current = self._load(batch_id)
                target = next(item for item in current["rows"] if item["row_number"] == row_number)
                saved_attempt = next(
                    item for item in target["attempts"] if item["run_id"] == run_id
                )
                for key in (
                    "status", "task_url", "result_url", "output", "outputs", "error"
                ):
                    saved_attempt[key] = result[key]
                target.update({key: result[key] for key in saved_attempt if key != "row_id"})
                current["output_fields"] = _union_output_fields(current["rows"])
                self._save(current)

    def _execute_row(
        self,
        workflow_id: str,
        original: dict[str, str],
        mapping: dict[str, str],
        row_id: str,
        row_number: int,
        provider: str,
        *,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        recipe = self.recipe_store.get(workflow_id)
        run_id = run_id or uuid.uuid4().hex
        values = {field: original[column] for field, column in mapping.items()}
        try:
            result = submit_recipe(
                recipe,
                values,
                trace_path=self.trace_path,
                scheduler_path=self.scheduler_path,
                artifacts_path=self.artifacts_path,
                approved=True,
                provider=provider,
                run_id=run_id,
            )
            status = result.get("status")
            if status != "completed":
                raise RuntimeError(f"工作流未完成：{status or '未知状态'}")
            output = result.get("output", "")
            if not isinstance(output, str):
                output = json.dumps(output, ensure_ascii=False)
            outputs = _output_values(output)
            result_url = f"/api/task-recipes/{recipe.id}/runs/{run_id}/artifact"
            error = None
        except Exception as exception:
            status = "failed"
            output = None
            outputs = {}
            result_url = None
            error = {"type": type(exception).__name__, "message": str(exception)[:500]}
        self.recipe_store.record_run(recipe.id, {"run_id": run_id, "status": status})
        return {
            "row_number": row_number,
            "row_id": row_id,
            "run_id": run_id,
            "status": status,
            "task_url": f"/api/runs/{run_id}",
            "result_url": result_url,
            "output": output,
            "outputs": outputs,
            "error": error,
        }

    def _finish(self, batch: dict[str, Any]) -> None:
        statuses = {row["status"] for row in batch["rows"]}
        if statuses & {"waiting", "running"}:
            batch["status"] = "running"
            return
        if statuses == {"completed"}:
            batch["status"] = "completed"
        else:
            batch["status"] = "completed_with_errors"
        batch["finished_at"] = _now()

    def _path(self, batch_id: str) -> Path:
        if not isinstance(batch_id, str) or len(batch_id) != 32 or not batch_id.isalnum():
            raise ValueError("表格任务编号无效")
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
    reader = csv.DictReader(io.StringIO(text.removeprefix("\ufeff"), newline=""))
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
        field.name
        for field in recipe.fields
        if field.required and not result.get(field.name)
    ]
    if missing and require_required:
        raise ValueError(f"请为必填工作流输入选择 CSV 列：{', '.join(missing)}")
    return {key: value for key, value in result.items() if value}


def _validate_id_column(columns: list[str], id_column: str | None) -> None:
    if id_column and id_column not in columns:
        raise ValueError(f"CSV 中没有原始行标识列：{id_column}")


def _selected_row_indexes(row_numbers: list[int], row_count: int) -> list[int]:
    if not isinstance(row_numbers, list) or not row_numbers:
        raise ValueError("请选择至少一行试跑")
    if any(not isinstance(number, int) or isinstance(number, bool) for number in row_numbers):
        raise ValueError("试跑行号必须是整数")
    if len(row_numbers) != len(set(row_numbers)):
        raise ValueError("试跑行号不能重复")
    indexes = [number - 2 for number in row_numbers]
    if any(index < 0 or index >= row_count for index in indexes):
        raise ValueError("试跑行号超出 CSV 数据范围")
    return indexes


def _normalize_row_updates(
    updates: dict[int | str, dict[str, str]], columns: list[str]
) -> dict[int, dict[str, str]]:
    normalized = {}
    for raw_number, values in updates.items():
        try:
            row_number = int(raw_number)
        except (TypeError, ValueError) as error:
            raise ValueError(f"无效的 CSV 行号：{raw_number}") from error
        if row_number in normalized or not isinstance(values, dict):
            raise ValueError("每行输入修正必须是唯一行号对应的对象")
        if set(values) - set(columns) or any(
            not isinstance(value, str) for value in values.values()
        ):
            raise ValueError("行输入修正只能包含 CSV 原有列及文本值")
        normalized[row_number] = values
    return normalized


def _output_values(output: str) -> dict[str, str]:
    try:
        value = json.loads(output)
    except json.JSONDecodeError:
        value = None
    if isinstance(value, dict) and value:
        return {name: _output_cell(item) for name, item in value.items()}
    return {_TEXT_OUTPUT_FIELD: output}


def _output_cell(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _input_columns(rows: list[dict[str, Any]]) -> list[str]:
    columns = []
    for row in rows:
        for column in row.get("original", {}):
            if column not in columns:
                columns.append(column)
    return columns


def _export_column(name: str, used: set[str], collision_prefix: str) -> str:
    candidate = name if name not in used else f"{collision_prefix}{name}"
    base = candidate
    suffix = 2
    while candidate in used:
        candidate = f"{base}（{suffix}）"
        suffix += 1
    used.add(candidate)
    return candidate


def _union_output_fields(rows: list[dict[str, Any]]) -> list[str]:
    fields = []
    for row in rows:
        outputs = row.get("outputs", {})
        for field in outputs:
            if field not in fields:
                fields.append(field)
        for attempt in row.get("attempts", []):
            for field in attempt.get("outputs", {}):
                if field not in fields:
                    fields.append(field)
    return fields


def _now() -> str:
    return datetime.now(UTC).isoformat()
