"""Persist CSV batches and execute their rows with the saved-workflow runner."""

from __future__ import annotations

import csv
import io
import json
import re
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..run_to_workflow import RunWorkflowDefinition
from ..run_to_workflow.service import RunWorkflowService
from ..workflow_input_forms import validate_workflow_input_values

_TERMINAL_RUN_STATUSES = {"succeeded", "failed", "rejected", "stopped", "cancelled"}
_TEXT_OUTPUT_FIELD = "输出"


class BatchWorkflowRunService:
    """Store CSV batches while running every row as a normal workflow run."""

    def __init__(
        self,
        data_dir: str | Path,
        workflow_service: RunWorkflowService | None = None,
    ):
        self.root = Path(data_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.run_service = workflow_service or RunWorkflowService(self.root)
        self.workflow_store = self.run_service.definitions
        self.batch_dir = self.root / "batch-workflow-runs"
        self.batch_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._threads: dict[str, threading.Thread] = {}

    def workflows(self) -> list[dict[str, Any]]:
        return [
            {
                "id": workflow.id,
                "name": workflow.name,
                "description": workflow.description,
                "fields": [field.to_dict() for field in workflow.input_fields],
            }
            for workflow in self.workflow_store.list()
        ]

    def preview(
        self,
        workflow_id: str,
        csv_text: str,
        mapping: dict[str, str] | None = None,
        id_column: str | None = None,
    ) -> dict[str, Any]:
        workflow = self.workflow_store.get(workflow_id)
        columns, rows = _read_csv(csv_text)
        selected = _mapping(workflow, columns, mapping or {}, require_required=False)
        _validate_id_column(columns, id_column)
        return {
            "workflow": {"id": workflow.id, "name": workflow.name},
            "fields": [field.to_dict() for field in workflow.input_fields],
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
        """Run selected CSV rows through the saved-workflow service."""
        workflow = self.workflow_store.get(workflow_id)
        columns, values = _read_csv(csv_text)
        selected_mapping = _mapping(workflow, columns, mapping, require_required=True)
        _validate_id_column(columns, id_column)
        indexes = _selected_row_indexes(row_numbers, len(values))
        rows = [
            self._execute_row(
                workflow,
                values[index],
                selected_mapping,
                str(values[index][id_column]) if id_column else str(index + 2),
                index + 2,
                provider,
            )
            for index in indexes
        ]
        return {
            "workflow_id": workflow.id,
            "workflow_name": workflow.name,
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
        workflow = self.workflow_store.get(workflow_id)
        columns, values = _read_csv(csv_text)
        selected_mapping = _mapping(workflow, columns, mapping, require_required=True)
        _validate_id_column(columns, id_column)
        if not values:
            raise ValueError("CSV 中没有可运行的记录")
        batch_id = uuid.uuid4().hex
        batch = {
            "id": batch_id,
            "workflow_id": workflow.id,
            "workflow_name": workflow.name,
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
                raise ValueError("只有等待中的批次可以启动")
            batch["provider"] = provider
            batch["status"] = "running"
            batch["started_at"] = _now()
            self._save(batch)
            thread = threading.Thread(
                target=self._dispatch,
                args=(batch_id,),
                name=f"batch-workflow-{batch_id[:8]}",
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
                raise ValueError("批次运行期间不能重试")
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
                raise ValueError(f"CSV 中没有这些行号：{', '.join(map(str, sorted(unknown)))}")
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
            batch["started_at"] = _now()
            self._save(batch)
            thread = threading.Thread(
                target=self._dispatch,
                args=(batch_id,),
                name=f"batch-workflow-retry-{batch_id[:8]}",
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
        input_headers = [_export_column(column, used_columns, "输入：") for column in input_columns]
        metadata_columns = ["原始行标识", "运行编号", "运行链接", "运行状态", "失败说明"]
        metadata_headers = [
            _export_column(column, used_columns, "运行：") for column in metadata_columns
        ]
        output_headers = [
            _export_column(field, used_columns, "结果：") for field in selected
        ]
        output = io.StringIO(newline="")
        headers = [*input_headers, *metadata_headers, *output_headers]
        writer = csv.DictWriter(output, fieldnames=headers, lineterminator="\n")
        writer.writeheader()
        for row in batch["rows"]:
            original = row.get("original", {})
            record = {
                **{
                    header: original.get(column, "")
                    for column, header in zip(input_columns, input_headers, strict=True)
                },
                **dict(zip(metadata_headers, (
                    row.get("row_id", row.get("row_number", "")),
                    row.get("run_id") or "",
                    row.get("result_url") or row.get("task_url") or "",
                    row.get("status", ""),
                    _export_error(row.get("error")),
                ), strict=True)),
                **{
                    header: row.get("outputs", {}).get(field, "")
                    for field, header in zip(selected, output_headers, strict=True)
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
                workflow_id = batch["workflow_id"]
                workflow = self.workflow_store.get(workflow_id)
                row_number = row["row_number"]
                original = dict(row["original"])
                mapping = dict(batch["mapping"])
                provider = batch["provider"]
                row["status"] = "running"
                self._save(batch)

            result = self._execute_row(
                workflow,
                original,
                mapping,
                row["row_id"],
                row_number,
                provider,
            )
            with self._lock:
                current = self._load(batch_id)
                target = next(item for item in current["rows"] if item["row_number"] == row_number)
                attempt = {
                    key: result.get(key)
                    for key in (
                        "run_id",
                        "row_id",
                        "status",
                        "task_url",
                        "result_url",
                        "output",
                        "outputs",
                        "error",
                    )
                }
                target["attempts"].append(attempt)
                target.update({key: result[key] for key in attempt if key != "row_id"})
                current["output_fields"] = _union_output_fields(current["rows"])
                self._save(current)

    def _execute_row(
        self,
        workflow: RunWorkflowDefinition,
        original: dict[str, str],
        mapping: dict[str, str],
        row_id: str,
        row_number: int,
        provider: str,
    ) -> dict[str, Any]:
        run_id = None
        task_url = None
        error = None
        outputs: dict[str, str] = {}
        output = None
        status = "failed"
        try:
            values = _workflow_values(workflow, original, mapping)
            started = self.run_service.start(workflow.id, values)
            run_id = started["run_id"]
            task_url = f"/run-replay/{run_id}"
            while True:
                detail = self.run_service.detail(run_id)
                run_status = detail.get("status")
                if run_status in _TERMINAL_RUN_STATUSES:
                    break
                time.sleep(0.1)
            if run_status == "succeeded":
                status = "completed"
                output, outputs = _run_output(detail)
            else:
                status = "failed"
                error = _run_error(detail, run_status)
        except Exception as exception:
            error = {"type": type(exception).__name__, "message": str(exception)[:500]}
        return {
            "row_number": row_number,
            "row_id": row_id,
            "run_id": run_id,
            "status": status,
            "task_url": task_url,
            "result_url": task_url,
            "output": output,
            "outputs": outputs,
            "error": error,
        }

    def _finish(self, batch: dict[str, Any]) -> None:
        statuses = {row["status"] for row in batch["rows"]}
        if statuses & {"waiting", "running"}:
            batch["status"] = "running"
        elif statuses == {"completed"}:
            batch["status"] = "completed"
            batch["finished_at"] = _now()
        else:
            batch["status"] = "completed_with_errors"
            batch["finished_at"] = _now()

    def _path(self, batch_id: str) -> Path:
        if not isinstance(batch_id, str) or len(batch_id) != 32 or not batch_id.isalnum():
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
    workflow: RunWorkflowDefinition,
    columns: list[str],
    selected: dict[str, str],
    *,
    require_required: bool,
) -> dict[str, str]:
    known_fields = {field.name for field in workflow.input_fields}
    if unknown := set(selected) - known_fields:
        raise ValueError(f"工作流没有这些输入字段：{', '.join(sorted(unknown))}")
    result = dict(selected)
    for field in workflow.input_fields:
        result.setdefault(field.name, field.name if field.name in columns else "")
    unknown_columns = {column for column in result.values() if column and column not in columns}
    if unknown_columns:
        raise ValueError(f"CSV 没有这些列：{', '.join(sorted(unknown_columns))}")
    missing = [
        field.name
        for field in workflow.input_fields
        if field.required and field.default is None and not result.get(field.name)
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


def _workflow_values(
    workflow: RunWorkflowDefinition,
    original: dict[str, str],
    mapping: dict[str, str],
) -> dict[str, Any]:
    fields_by_name = {field.name: field for field in workflow.input_fields}
    values = {}
    for name, column in mapping.items():
        field = fields_by_name[name]
        raw = original[column]
        if field.kind in {"text", "textarea"}:
            value: Any = raw
        elif field.kind == "number":
            if not raw.strip():
                value = raw
            elif re.fullmatch(r"[+-]?\d+", raw.strip()):
                value = int(raw)
            else:
                value = float(raw)
        elif field.kind == "select":
            value = next(
                (option.value for option in field.options if str(option.value) == raw),
                raw,
            )
        else:
            value = json.loads(raw)
        values[field.task_id] = value
    return validate_workflow_input_values(workflow.input_fields, values)


def _run_output(detail: dict[str, Any]) -> tuple[str, dict[str, str]]:
    steps = detail.get("steps") or []
    successful = [step for step in steps if step.get("status") == "succeeded"]
    value = successful[-1].get("output") if successful else None
    if isinstance(value, dict) and value:
        outputs = {name: _output_cell(item) for name, item in value.items()}
    else:
        outputs = {_TEXT_OUTPUT_FIELD: _output_cell(value)}
    return _output_cell(value), outputs


def _run_error(detail: dict[str, Any], status: str) -> dict[str, str]:
    if detail.get("error"):
        error = detail["error"]
        if isinstance(error, dict):
            return {
                "type": str(error.get("type", status)),
                "message": str(error.get("message", error))[:500],
            }
        return {"type": status, "message": str(error)[:500]}
    for step in detail.get("steps", []):
        if step.get("error"):
            error = step["error"]
            return {
                "type": str(error.get("type", status)) if isinstance(error, dict) else status,
                "message": str(error.get("message", error))[:500]
                if isinstance(error, dict) else str(error)[:500],
            }
    return {"type": status, "message": f"工作流运行结束，状态为 {status}"}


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


def _export_error(error: Any) -> str:
    if error is None:
        return ""
    if isinstance(error, dict):
        message = error.get("message")
        return str(message if message is not None else error.get("type", ""))
    return str(error)


def _union_output_fields(rows: list[dict[str, Any]]) -> list[str]:
    fields = []
    for row in rows:
        for field in row.get("outputs", {}):
            if field not in fields:
                fields.append(field)
        for attempt in row.get("attempts", []):
            for field in attempt.get("outputs", {}):
                if field not in fields:
                    fields.append(field)
    return fields


def _now() -> str:
    return datetime.now(UTC).isoformat()
