"""Compare steps from saved workflow runs."""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, time
from numbers import Real
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..artifact_store import ArtifactStoreError, FileArtifactStore
from ..run_replay.runner import (
    _graph_from_record,
    _read_json_artifact,
    _read_record,
    show_run,
)
from .logs import render_run_logs_json, render_run_logs_markdown


class RunComparisonStore:
    """Read saved run records and align their steps by step ID."""

    def __init__(self, runs_dir: str | Path, artifacts_dir: str | Path):
        self.runs_dir = Path(runs_dir)
        self.artifacts_dir = Path(artifacts_dir)

    def list_runs(
        self,
        name: str | None = None,
        status: str | None = None,
        start: str | date | datetime | None = None,
        end: str | date | datetime | None = None,
    ) -> list[dict[str, Any]]:
        start_at = self._parse_history_boundary(start, "start", end_of_day=False)
        end_at = self._parse_history_boundary(end, "end", end_of_day=True)
        if start_at is not None and end_at is not None and start_at > end_at:
            raise ValueError("start must not be after end")
        if name is not None and not isinstance(name, str):
            raise ValueError("name must be a string")
        if status is not None and not isinstance(status, str):
            raise ValueError("status must be a string")

        name_query = name.casefold() if name else None
        status_query = status if status else None
        runs = []
        for path in sorted(self.runs_dir.glob("*.json")):
            try:
                record = _read_record(self.runs_dir, path.stem)
                graph = _graph_from_record(record)
            except (OSError, ValueError):
                continue
            workflow = record.get("workflow", {})
            if not isinstance(workflow, dict):
                workflow = {}
            workflow_id = workflow.get("id")
            objective = self._objective(record)
            saved_task = record.get("task", {})
            if not isinstance(saved_task, dict):
                saved_task = {}
            workflow_name = next(
                (
                    value
                    for value in (
                        workflow.get("title"),
                        workflow.get("name"),
                        workflow.get("display_name"),
                        objective,
                        workflow_id,
                    )
                    if isinstance(value, str) and value.strip()
                ),
                None,
            )
            tasks = workflow.get("tasks", [])
            if not isinstance(tasks, list):
                tasks = []
            task_names = []
            task_ids = []
            search_values = [
                workflow_id,
                workflow.get("title"),
                workflow.get("name"),
                workflow.get("display_name"),
                objective,
                record.get("workflow_id"),
                record.get("objective"),
                record.get("task_goal"),
                record.get("goal"),
                record.get("description"),
                saved_task.get("id"),
                saved_task.get("name"),
                saved_task.get("display_name"),
                saved_task.get("objective"),
                saved_task.get("goal"),
                saved_task.get("description"),
            ]
            for task in tasks:
                if not isinstance(task, dict):
                    continue
                task_id = task.get("id")
                task_name = task.get("name")
                if isinstance(task_id, str):
                    task_ids.append(task_id)
                if isinstance(task_name, str):
                    task_names.append(task_name)
                search_values.extend(
                    (
                        task_id,
                        task_name,
                        task.get("display_name"),
                        task.get("objective"),
                        task.get("goal"),
                        task.get("description"),
                    )
                )

            run_status = record.get("status", "unknown")
            if status_query is not None and run_status != status_query:
                continue
            if name_query is not None and not any(
                isinstance(value, str) and name_query in value.casefold()
                for value in search_values
            ):
                continue

            created_at, run_timestamp = self._history_timestamp(record)
            if start_at is not None and (
                run_timestamp is None or run_timestamp < start_at
            ):
                continue
            if end_at is not None and (run_timestamp is None or run_timestamp > end_at):
                continue

            runs.append(
                {
                    "run_id": record["run_id"],
                    "status": run_status,
                    "kind": record.get("kind", "unknown"),
                    "source_run_id": record.get("source_run_id"),
                    "workflow_id": workflow_id,
                    "workflow_name": workflow_name,
                    "task_names": task_names,
                    "task_ids": task_ids,
                    "created_at": created_at,
                    "step_count": len(graph.tasks),
                    "result_summary": self._result_summary(record, run_status),
                    "detail_url": self._detail_url(record["run_id"]),
                }
            )
        return runs

    def filter_run_logs(
        self,
        run_id: str,
        *,
        step_ids: list[str] | None = None,
        status: str | None = None,
        keywords: list[str] | None = None,
        level: str | None = None,
    ) -> dict[str, Any]:
        """Return artifact-resolved step logs matching the supplied filters."""
        if status is not None and not isinstance(status, str):
            raise ValueError("status must be a string")
        if level is not None and not isinstance(level, str):
            raise ValueError("level must be a string")
        if level is not None and level not in {"error", "warning", "info"}:
            raise ValueError("level must be error, warning, or info")
        selected_ids = self._log_filter_values(step_ids, "step_ids")
        keyword_values = self._log_filter_values(keywords, "keywords")
        keyword_queries = [keyword.casefold() for keyword in keyword_values]
        run = show_run(run_id, runs=self.runs_dir, artifacts=self.artifacts_dir)
        selected_id_set = set(selected_ids)
        matched_steps = []
        for step in run.get("steps", []):
            if selected_id_set and step.get("step_id") not in selected_id_set:
                continue
            if status and step.get("status") != status:
                continue
            step_level = self._run_log_level(step.get("status"))
            if level is not None and step_level != level:
                continue
            searchable = "\n".join(
                (
                    str(step.get("step_id", "")),
                    json.dumps(step.get("input"), ensure_ascii=False, sort_keys=True),
                    json.dumps(step.get("output"), ensure_ascii=False, sort_keys=True),
                    str(step.get("error") or ""),
                )
            ).casefold()
            if keyword_queries and not all(
                query in searchable for query in keyword_queries
            ):
                continue
            matched_steps.append({**step, "level": step_level})

        workflow = run.get("workflow", {})
        workflow_id = workflow.get("id") if isinstance(workflow, dict) else None
        filters = {
            "step_ids": selected_ids,
            "status": status,
            "keywords": keyword_values,
        }
        if level is not None:
            filters["level"] = level

        return {
            "run_id": run.get("run_id"),
            "status": run.get("status", "unknown"),
            "kind": run.get("kind"),
            "workflow_id": workflow_id,
            "workflow": workflow,
            "duration_ms": run.get("duration_ms"),
            "filters": filters,
            "match_count": len(matched_steps),
            "steps": matched_steps,
            "generated_output_paths": run.get("已生成成果路径", []),
            "failed_steps": run.get("失败步骤", []),
            "error_summary": run.get("错误摘要", "没有失败或超时步骤"),
        }

    @staticmethod
    def _run_log_level(status: Any) -> str:
        if isinstance(status, str) and status in {"failed", "timed_out", "rejected"}:
            return "error"
        if isinstance(status, str) and status in {
            "skipped",
            "cancelled",
            "awaiting_approval",
            "awaiting_input",
        }:
            return "warning"
        return "info"

    @staticmethod
    def _log_filter_values(values: list[str] | None, label: str) -> list[str]:
        if values is None:
            return []
        if isinstance(values, str) or not isinstance(values, list):
            raise ValueError(f"{label} must be a list of strings")
        if any(not isinstance(value, str) for value in values):
            raise ValueError(f"{label} must be a list of strings")
        return list(values)

    @staticmethod
    def _parse_history_datetime(value: Any, *, end_of_day: bool = False) -> datetime:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, date):
            parsed = datetime.combine(
                value,
                time.max if end_of_day else time.min,
                tzinfo=UTC,
            )
        elif isinstance(value, str):
            text = value.strip()
            if not text:
                raise ValueError("timestamp must not be empty")
            try:
                parsed_date = date.fromisoformat(text)
            except ValueError:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            else:
                parsed = datetime.combine(
                    parsed_date,
                    time.max if end_of_day else time.min,
                    tzinfo=UTC,
                )
        elif isinstance(value, Real) and not isinstance(value, bool):
            if not math.isfinite(value):
                raise ValueError("timestamp must be finite")
            parsed = datetime.fromtimestamp(value, tz=UTC)
        else:
            raise ValueError("timestamp must be an ISO date or datetime")

        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)

    @classmethod
    def _parse_history_boundary(
        cls,
        value: str | date | datetime | None,
        label: str,
        *,
        end_of_day: bool,
    ) -> datetime | None:
        if value is None:
            return None
        try:
            return cls._parse_history_datetime(value, end_of_day=end_of_day)
        except (OverflowError, OSError, TypeError, ValueError) as error:
            raise ValueError(f"{label} must be an ISO date or datetime") from error

    @classmethod
    def _history_timestamp(
        cls, record: dict[str, Any]
    ) -> tuple[str | None, datetime | None]:
        for key in ("created_at", "started_at", "start_time", "start_timestamp", "start"):
            value = record.get(key)
            if value in (None, ""):
                continue
            try:
                timestamp = cls._parse_history_datetime(value)
            except (OverflowError, OSError, TypeError, ValueError):
                continue
            display_value = value.isoformat() if isinstance(value, (date, datetime)) else str(value)
            return display_value, timestamp
        return None, None

    @staticmethod
    def _result_summary(record: dict[str, Any], status: Any) -> str:
        outcomes = record.get("outcomes", {})
        counts = outcomes.get("summary", {}) if isinstance(outcomes, dict) else {}
        if not isinstance(counts, dict) and isinstance(outcomes, dict):
            counts = {}
        if not counts and isinstance(outcomes, dict):
            rows = outcomes.get("outcomes", [])
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict) and isinstance(row.get("state"), str):
                        state = row["state"]
                        counts[state] = counts.get(state, 0) + 1
        parts = [
            f"{count} {state}"
            for state, count in counts.items()
            if isinstance(state, str)
            and isinstance(count, int)
            and not isinstance(count, bool)
            and count > 0
        ]
        return ", ".join(parts) if parts else str(status)

    def compare(self, left_run_id: str, right_run_id: str) -> dict[str, Any]:
        left = self._load_run(left_run_id)
        right = self._load_run(right_run_id)
        left_record, left_order, left_steps = left
        right_record, right_order, right_steps = right

        step_ids = left_order + [step_id for step_id in right_order if step_id not in left_steps]
        steps = []
        for step_id in step_ids:
            left_step = left_steps.get(step_id)
            right_step = right_steps.get(step_id)
            if left_step is None:
                change = "added"
                differences = ["step"]
            elif right_step is None:
                change = "removed"
                differences = ["step"]
            else:
                differences = [
                    field
                    for field in ("status", "input", "output", "duration")
                    if (
                        (
                            left_step[field],
                            left_step.get(f"{field}_available"),
                        )
                        != (
                            right_step[field],
                            right_step.get(f"{field}_available"),
                        )
                        if field in {"input", "output"}
                        else left_step[field] != right_step[field]
                    )
                ]
                change = "changed" if differences else "unchanged"
            steps.append(
                {
                    "step_id": step_id,
                    "change": change,
                    "differences": differences,
                    "left": left_step,
                    "right": right_step,
                }
            )

        left_parameters = self._parameters(left_record)
        right_parameters = self._parameters(right_record)
        parameter_differences = self._parameter_differences(
            left_order, right_order, left_parameters, right_parameters
        )
        failures = self._failures(left_record, left_steps) + self._failures(
            right_record, right_steps
        )
        left_objective = self._objective(left_record)
        right_objective = self._objective(right_record)
        objective = {
            "left": left_objective,
            "right": right_objective,
            "changed": left_objective != right_objective,
        }
        left_result = self._final_result(left_record, left_steps)
        right_result = self._final_result(right_record, right_steps)
        final_result = {
            "left": left_result,
            "right": right_result,
            "changed": left_result != right_result,
        }
        summary = {
            "status": (
                "changed"
                if parameter_differences
                or objective["changed"]
                or final_result["changed"]
                or any(step["change"] != "unchanged" for step in steps)
                else "unchanged"
            ),
            "step_count": len(steps),
            "changed_steps": sum(step["change"] == "changed" for step in steps),
            "added_steps": sum(step["change"] == "added" for step in steps),
            "removed_steps": sum(step["change"] == "removed" for step in steps),
            "parameter_differences": len(parameter_differences),
            "failures": len(failures),
        }

        return {
            "left": self._run_summary(left_record, left_steps),
            "right": self._run_summary(right_record, right_steps),
            "summary": summary,
            "objective": objective,
            "final_result": final_result,
            "parameters": {
                "left": left_parameters,
                "right": right_parameters,
                "differences": parameter_differences,
            },
            "failures": failures,
            "steps": steps,
        }

    def compare_many(self, run_ids: list[str]) -> dict[str, Any]:
        if not isinstance(run_ids, list):
            raise ValueError("运行 ID 必须是列表")
        if len(run_ids) < 2:
            raise ValueError("比较至少需要两个运行 ID")
        if any(not isinstance(run_id, str) or not run_id.strip() for run_id in run_ids):
            raise ValueError("运行 ID 必须是非空字符串")
        if len(set(run_ids)) != len(run_ids):
            raise ValueError("运行 ID 不能重复")

        comparisons = [self.compare(run_ids[0], run_id) for run_id in run_ids[1:]]
        baseline = comparisons[0]
        runs = [
            {
                **baseline["left"],
                "objective": baseline["objective"]["left"],
                "final_result": baseline["final_result"]["left"],
            }
        ]
        runs.extend(
            {
                **comparison["right"],
                "objective": comparison["objective"]["right"],
                "final_result": comparison["final_result"]["right"],
            }
            for comparison in comparisons
        )
        return {
            "baseline_run_id": run_ids[0],
            "runs": runs,
            "comparisons": comparisons,
        }

    def _load_run(self, run_id: str) -> tuple[dict[str, Any], list[str], dict[str, dict[str, Any]]]:
        record = _read_record(self.runs_dir, run_id)
        graph = _graph_from_record(record)
        artifact_store = FileArtifactStore(self.artifacts_dir)
        allowed_scopes = record.get("artifact_scopes", [])
        saved_steps = record.get("steps", {})
        outcomes = record.get("outcomes", {})
        outcome_rows = outcomes.get("outcomes", []) if isinstance(outcomes, dict) else []
        conditional_run = bool(
            outcomes.get("condition_results") if isinstance(outcomes, dict) else False
        )
        outcome_states = {
            row["task_id"]: row["state"]
            for row in outcome_rows
            if isinstance(row, dict)
            and isinstance(row.get("task_id"), str)
            and isinstance(row.get("state"), str)
        }
        errors = {
            row["task_id"]: row.get("error")
            for row in outcome_rows
            if isinstance(row, dict) and isinstance(row.get("task_id"), str)
        }
        steps = {}
        for step_id in graph.topological_order():
            saved = saved_steps.get(step_id, {}) if isinstance(saved_steps, dict) else {}
            if not isinstance(saved, dict):
                saved = {}
            input_value, input_available = self._read_artifact(
                artifact_store, saved.get("input_ref"), allowed_scopes
            )
            output_value, output_available = self._read_artifact(
                artifact_store, saved.get("output_ref"), allowed_scopes
            )
            steps[step_id] = {
                "step_id": step_id,
                "status": saved.get(
                    "status",
                    outcome_states.get(step_id, "missing") if conditional_run else "missing",
                ),
                "error": errors.get(step_id),
                "input": input_value,
                "input_available": input_available,
                "output": output_value,
                "output_available": output_available,
                "duration": self._duration_seconds(saved),
                "detail_url": self._detail_url(run_id),
                "step_url": self._step_url(run_id, step_id),
            }
        return record, list(graph.topological_order()), steps

    @staticmethod
    def _read_artifact(
        artifact_store: FileArtifactStore,
        reference: Any,
        allowed_scopes: list[str],
    ) -> tuple[Any, bool]:
        """Read one optional run artifact without aborting the comparison."""
        if not reference:
            return None, False
        try:
            return _read_json_artifact(artifact_store, reference, allowed_scopes), True
        except (ArtifactStoreError, OSError, TypeError, ValueError, KeyError):
            return None, False

    @staticmethod
    def _objective(record: dict[str, Any]) -> Any:
        task = record.get("task", {})
        workflow = record.get("workflow", {})
        for source, keys in (
            (record, ("objective", "task_goal", "goal", "description")),
            (task if isinstance(task, dict) else {}, ("objective", "goal", "description")),
            (workflow if isinstance(workflow, dict) else {}, ("objective", "goal", "description")),
        ):
            for key in keys:
                value = source.get(key)
                if value not in (None, ""):
                    return value
        return None

    @staticmethod
    def _final_result(record: dict[str, Any], steps: dict[str, dict[str, Any]]) -> dict[str, Any]:
        status = record.get("status", "unknown")
        outputs = {}
        missing_outputs = []
        if status == "succeeded":
            workflow = record.get("workflow", {})
            tasks = workflow.get("tasks", []) if isinstance(workflow, dict) else []
            if not isinstance(tasks, list):
                tasks = []
            dependencies: set[str] = set()
            for task in tasks:
                if not isinstance(task, dict):
                    continue
                depends_on = task.get("depends_on", [])
                if isinstance(depends_on, list):
                    dependencies.update(
                        dependency for dependency in depends_on if isinstance(dependency, str)
                    )
            for step_id, step in steps.items():
                if step_id in dependencies:
                    continue
                if step["status"] == "succeeded" and step.get("output_available", False):
                    outputs[step_id] = step["output"]
                else:
                    missing_outputs.append(step_id)
        result = {"status": status, "outputs": outputs}
        if missing_outputs:
            result["missing_outputs"] = missing_outputs
        return result

    @staticmethod
    def _parameters(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
        workflow = record.get("workflow", {})
        tasks = workflow.get("tasks", []) if isinstance(workflow, dict) else []
        parameters = {}
        if isinstance(tasks, list):
            for task in tasks:
                if not isinstance(task, dict) or not isinstance(task.get("id"), str):
                    continue
                payload = task.get("payload", {})
                parameters[task["id"]] = dict(payload) if isinstance(payload, dict) else {}
        overrides = record.get("input_overrides", {})
        if isinstance(overrides, dict):
            for step_id, value in overrides.items():
                if isinstance(step_id, str) and step_id in parameters:
                    parameters[step_id]["input"] = value
        return parameters

    @staticmethod
    def _parameter_differences(
        left_order: list[str],
        right_order: list[str],
        left: dict[str, dict[str, Any]],
        right: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        differences = []
        step_ids = left_order + [step_id for step_id in right_order if step_id not in left]
        for step_id in step_ids:
            left_payload = left.get(step_id)
            right_payload = right.get(step_id)
            fields = list(left_payload or {}) + [
                field for field in (right_payload or {}) if field not in (left_payload or {})
            ]
            for field in fields:
                has_left = left_payload is not None and field in left_payload
                has_right = right_payload is not None and field in right_payload
                left_value = left_payload.get(field) if has_left else None
                right_value = right_payload.get(field) if has_right else None
                if has_left and has_right and left_value == right_value:
                    continue
                change = "added" if not has_left else "removed" if not has_right else "changed"
                differences.append(
                    {
                        "step_id": step_id,
                        "field": field,
                        "name": f"{step_id} · {field}",
                        "change": change,
                        "left": left_value,
                        "right": right_value,
                    }
                )
        return differences

    @staticmethod
    def _failures(record: dict[str, Any], steps: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        failures = []
        for step_id, step in steps.items():
            if step["status"] not in {"failed", "timed_out"}:
                continue
            run_id = record["run_id"]
            failures.append(
                {
                    "run_id": run_id,
                    "step_id": step_id,
                    "status": step["status"],
                    "error": step["error"],
                    "detail_url": step["detail_url"],
                    "step_url": step["step_url"],
                }
            )
        return failures

    @staticmethod
    def _duration_seconds(step: dict[str, Any]) -> float | int | None:
        for key, divisor in (("duration", 1), ("duration_seconds", 1), ("duration_ms", 1000)):
            value = step.get(key)
            if isinstance(value, bool) or not isinstance(value, Real):
                continue
            if not math.isfinite(value) or value < 0:
                continue
            return value / divisor
        return None

    @staticmethod
    def _run_summary(record: dict[str, Any], steps: dict[str, dict[str, Any]]) -> dict[str, Any]:
        run_id = record["run_id"]
        return {
            "run_id": run_id,
            "status": record.get("status", "unknown"),
            "kind": record.get("kind", "unknown"),
            "detail_url": RunComparisonStore._detail_url(run_id),
            "step_count": len(steps),
            "duration": RunComparisonStore._duration_seconds(record),
        }

    @staticmethod
    def _detail_url(run_id: str) -> str:
        return f"/run-replay/{quote(run_id, safe='')}"

    @staticmethod
    def _step_url(run_id: str, step_id: str) -> str:
        return f"{RunComparisonStore._detail_url(run_id)}#run-step-{quote(step_id, safe='')}"


__all__ = [
    "RunComparisonStore",
    "render_run_logs_json",
    "render_run_logs_markdown",
]
