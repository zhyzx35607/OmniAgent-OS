"""Compare steps from two saved workflow runs."""

from __future__ import annotations

import math
from numbers import Real
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..artifact_store import ArtifactStoreError, FileArtifactStore
from ..run_replay.runner import (
    _graph_from_record,
    _read_json_artifact,
    _read_record,
)


class RunComparisonStore:
    """Read saved run records and align their steps by step ID."""

    def __init__(self, runs_dir: str | Path, artifacts_dir: str | Path):
        self.runs_dir = Path(runs_dir)
        self.artifacts_dir = Path(artifacts_dir)

    def list_runs(self) -> list[dict[str, Any]]:
        runs = []
        for path in sorted(self.runs_dir.glob("*.json")):
            try:
                record = _read_record(self.runs_dir, path.stem)
                graph = _graph_from_record(record)
            except (OSError, ValueError):
                continue
            runs.append(
                {
                    "run_id": record["run_id"],
                    "status": record.get("status", "unknown"),
                    "kind": record.get("kind", "unknown"),
                    "workflow_id": record["workflow"].get("id"),
                    "step_count": len(graph.tasks),
                    "detail_url": self._detail_url(record["run_id"]),
                }
            )
        return runs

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
        }

    @staticmethod
    def _detail_url(run_id: str) -> str:
        return f"/run-replay/{quote(run_id, safe='')}"

    @staticmethod
    def _step_url(run_id: str, step_id: str) -> str:
        return f"{RunComparisonStore._detail_url(run_id)}#run-step-{quote(step_id, safe='')}"


__all__ = ["RunComparisonStore"]
