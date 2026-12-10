"""Compare steps from two saved workflow runs."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..artifact_store import FileArtifactStore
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
            runs.append({
                "run_id": record["run_id"],
                "status": record.get("status", "unknown"),
                "kind": record.get("kind", "unknown"),
                "workflow_id": record["workflow"].get("id"),
                "step_count": len(graph.tasks),
                "detail_url": self._detail_url(record["run_id"]),
            })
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
                    if left_step[field] != right_step[field]
                ]
                change = "changed" if differences else "unchanged"
            steps.append({
                "step_id": step_id,
                "change": change,
                "differences": differences,
                "left": left_step,
                "right": right_step,
            })

        return {
            "left": self._run_summary(left_record, left_steps),
            "right": self._run_summary(right_record, right_steps),
            "steps": steps,
        }

    def _load_run(
        self, run_id: str
    ) -> tuple[dict[str, Any], list[str], dict[str, dict[str, Any]]]:
        record = _read_record(self.runs_dir, run_id)
        graph = _graph_from_record(record)
        artifact_store = FileArtifactStore(self.artifacts_dir)
        allowed_scopes = record.get("artifact_scopes", [])
        saved_steps = record.get("steps", {})
        steps = {}
        for step_id in graph.topological_order():
            saved = saved_steps.get(step_id, {})
            steps[step_id] = {
                "step_id": step_id,
                "status": saved.get("status", "missing"),
                "input": (
                    _read_json_artifact(artifact_store, saved["input_ref"], allowed_scopes)
                    if saved.get("input_ref") else None
                ),
                "output": (
                    _read_json_artifact(artifact_store, saved["output_ref"], allowed_scopes)
                    if saved.get("output_ref") else None
                ),
                "duration": self._duration_seconds(saved),
                "detail_url": self._detail_url(run_id),
            }
        return record, list(graph.topological_order()), steps

    @staticmethod
    def _duration_seconds(step: dict[str, Any]) -> float | int | None:
        if step.get("duration") is not None:
            return step["duration"]
        if step.get("duration_seconds") is not None:
            return step["duration_seconds"]
        if step.get("duration_ms") is not None:
            return step["duration_ms"] / 1000
        return None

    @staticmethod
    def _run_summary(
        record: dict[str, Any], steps: dict[str, dict[str, Any]]
    ) -> dict[str, Any]:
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


__all__ = ["RunComparisonStore"]
