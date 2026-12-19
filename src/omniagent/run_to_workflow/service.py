"""Background execution and durable progress for saved task workflows."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any

from ..run_replay.runner import (
    _validate_operations,
    decide_approval,
    preview_resume_run,
    show_run,
)
from ..run_replay.runner import retry_failed_run as retry_failed_run_record
from ..workflow_input_forms import validate_workflow_input_values
from . import (
    RunWorkflowDefinition,
    RunWorkflowStore,
    create_run_from_workflow,
    resume_human_input,
)

logger = logging.getLogger(__name__)


class RunWorkflowService:
    """Launch saved workflows and expose their latest durable execution state."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.runs = self.root / "run-replay"
        self.artifacts = self.root / "run-replay-artifacts"
        self.output_directory = self.root / "workflow-output"
        self.progress_dir = self.root / "run-replay-progress"
        self.favorites_dir = self.root / "run-replay-favorites"
        self.progress_dir.mkdir(parents=True, exist_ok=True)
        self.definitions = RunWorkflowStore(self.root / "run-workflows")
        self._human_input_lock = threading.Lock()

    def start(self, workflow_id: str, values: object) -> dict[str, str]:
        definition = self.definitions.get(workflow_id)
        if not isinstance(values, dict):
            raise ValueError("工作流参数必须是 JSON 对象。")
        validated = validate_workflow_input_values(definition.input_fields, values)
        graph = definition.graph_with_values(validated)
        _validate_operations(graph.tasks)
        run_id = uuid.uuid4().hex
        initial = {
            "run_id": run_id,
            "workflow_id": definition.id,
            "workflow": definition.as_run_replay_workflow(),
            "kind": "original",
            "status": "running",
            "steps": [
                {"step_id": task_id, "status": "pending", "output": None, "error": None}
                for task_id in graph.topological_order()
            ],
        }
        self._write_progress(run_id, initial)
        thread = threading.Thread(
            target=self._execute,
            args=(run_id, definition, validated, initial),
            name=f"workflow-{run_id[:8]}",
            daemon=True,
        )
        try:
            thread.start()
        except Exception:
            logger.exception("Unable to start workflow run %s", run_id)
            initial["status"] = "failed"
            initial["error"] = "无法启动工作流运行，请查看服务器日志。"
            self._write_progress(run_id, initial)
        return {
            "run_id": run_id,
            "progress_url": f"/api/run-workflows/runs/{run_id}/progress",
            "result_url": f"/api/run-replay/{run_id}",
        }

    def progress(self, run_id: str) -> dict[str, Any]:
        progress_path = self._progress_path(run_id)
        record = self.runs / f"{run_id}.json"
        if record.is_file():
            return self._include_favorite(
                run_id, show_run(run_id, runs=self.runs, artifacts=self.artifacts)
            )
        try:
            progress = json.loads(progress_path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise KeyError(run_id) from error
        return self._include_favorite(run_id, progress)

    def list_runs(self, favorite: bool | None = None) -> list[dict[str, Any]]:
        """Return saved and currently running workflow records for the history page."""
        if favorite is not None and not isinstance(favorite, bool):
            raise ValueError("favorite must be a boolean")
        summaries: dict[str, tuple[int, dict[str, Any]]] = {}
        # Progress is scanned first so a durable run record takes precedence if
        # the process stopped between updating the run and progress snapshots.
        for directory in (self.progress_dir, self.runs):
            if not directory.is_dir():
                continue
            for path in directory.glob("*.json"):
                run_id = path.stem
                try:
                    self._progress_path(run_id)
                    record = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(record, dict) or record.get("run_id") != run_id:
                        continue
                    workflow = record.get("workflow")
                    if not isinstance(workflow, dict):
                        workflow = {}
                    summaries[run_id] = (path.stat().st_mtime_ns, {
                        "run_id": run_id,
                        "workflow": workflow,
                        "kind": record.get("kind", "original"),
                        "status": record.get("status", "unknown"),
                        "comparable": (self.runs / f"{run_id}.json").is_file(),
                        "favorite": self._is_favorite(run_id),
                        "executed_steps": record.get("executed_steps", [
                            step.get("step_id")
                            for step in record.get("steps", [])
                            if isinstance(step, dict) and step.get("status") == "succeeded"
                        ]),
                    })
                except (OSError, ValueError, json.JSONDecodeError):
                    logger.warning("Unable to read workflow run summary %s", path)
        ordered = [summary for _, summary in sorted(
            summaries.values(), key=lambda item: item[0], reverse=True
        )]
        if favorite is None:
            return ordered
        return [summary for summary in ordered if summary["favorite"] is favorite]

    def detail(self, run_id: str) -> dict[str, Any]:
        progress_path = self._progress_path(run_id)
        record = self.runs / f"{run_id}.json"
        if record.is_file():
            return self._include_favorite(
                run_id, show_run(run_id, runs=self.runs, artifacts=self.artifacts)
            )
        try:
            progress = json.loads(progress_path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise KeyError(run_id) from error
        return self._include_favorite(run_id, progress)

    def retry_failed_run(self, run_id: str) -> dict[str, Any]:
        """Create a linked run that retries an unsuccessful workflow run."""
        return retry_failed_run_record(
            run_id,
            runs=self.runs,
            artifacts=self.artifacts,
            output_directory=self.output_directory,
        )

    def preview_failed_run_retry(self, run_id: str) -> dict[str, Any]:
        """Preview which steps a linked retry of a saved run would execute."""
        return preview_resume_run(run_id, runs=self.runs)

    def set_favorite(self, run_id: str, favorite: bool) -> dict[str, Any]:
        """Persist a run's favorite state and return its updated detail."""
        if not isinstance(favorite, bool):
            raise ValueError("favorite must be a boolean")
        progress_path = self._progress_path(run_id)
        record_path = self.runs / f"{run_id}.json"
        if not progress_path.is_file() and not record_path.is_file():
            raise KeyError(run_id)

        self.favorites_dir.mkdir(parents=True, exist_ok=True)
        favorite_path = self.favorites_dir / f"{run_id}.json"
        payload = json.dumps({"favorite": favorite}, ensure_ascii=False, indent=2) + "\n"
        fd, temporary = tempfile.mkstemp(prefix=f".{run_id}.", dir=self.favorites_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, favorite_path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return self.detail(run_id)

    def decide_approval(
        self, run_id: str, decision: str, comment: str = ""
    ) -> dict[str, Any]:
        """Record a review comment or decision for a paused workflow run."""
        return decide_approval(
            run_id,
            decision,
            comment,
            runs=self.runs,
            artifacts=self.artifacts,
        )

    def submit_human_input(self, run_id: str, text: str) -> dict[str, Any]:
        """Save a user's text and continue the paused workflow from that step."""
        with self._human_input_lock:
            if not isinstance(text, str):
                raise ValueError("人工输入内容必须是文本。")
            run = self.detail(run_id)
            human_input = run.get("human_input")
            if (
                run.get("status") != "awaiting_input"
                or not isinstance(human_input, dict)
                or human_input.get("status") != "pending"
            ):
                raise ValueError("此运行当前不在等待人工输入。")

            resume_human_input(
                run_id,
                text,
                runs=self.runs,
                artifacts=self.artifacts,
                output_directory=self.output_directory,
            )
            updated = self.detail(run_id)
            self._write_progress(run_id, updated)
            return updated

    def _execute(
        self,
        run_id: str,
        definition: RunWorkflowDefinition,
        values: dict[str, Any],
        snapshot: dict[str, Any],
    ) -> None:
        def on_step(outcome: dict[str, Any]) -> None:
            step = next(
                row for row in snapshot["steps"] if row["step_id"] == outcome["task_id"]
            )
            step.update({
                "status": outcome["state"],
                "output": outcome.get("result"),
                "error": outcome.get("error"),
            })
            self._write_progress(run_id, snapshot)

        try:
            create_run_from_workflow(
                definition,
                runs=self.runs,
                artifacts=self.artifacts,
                values=values,
                run_id=run_id,
                on_step=on_step,
                output_directory=self.output_directory,
            )
            final = show_run(run_id, runs=self.runs, artifacts=self.artifacts)
            snapshot.clear()
            snapshot.update(final)
            self._write_progress(run_id, snapshot)
        except Exception:
            logger.exception("Workflow run %s failed", run_id)
            try:
                snapshot["status"] = "failed"
                snapshot["error"] = "工作流执行失败，请查看服务器日志。"
                self._write_progress(run_id, snapshot)
            except Exception:
                logger.exception("Unable to persist failed workflow run %s", run_id)

    def _write_progress(self, run_id: str, progress: dict[str, Any]) -> None:
        path = self._progress_path(run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(progress, ensure_ascii=False, indent=2, allow_nan=False)
        fd, temporary = tempfile.mkstemp(prefix=f".{run_id}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def _progress_path(self, run_id: str) -> Path:
        if len(run_id) != 32 or any(char not in "0123456789abcdef" for char in run_id):
            raise ValueError("run id must be a 32-character lowercase hexadecimal id")
        return self.progress_dir / f"{run_id}.json"

    def _favorite_path(self, run_id: str) -> Path:
        self._progress_path(run_id)
        return self.favorites_dir / f"{run_id}.json"

    def _is_favorite(self, run_id: str) -> bool:
        try:
            value = json.loads(self._favorite_path(run_id).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return False
        except (OSError, ValueError, json.JSONDecodeError):
            logger.warning("Unable to read workflow run favorite %s", run_id)
            return False
        if isinstance(value, dict) and isinstance(value.get("favorite"), bool):
            return value["favorite"]
        logger.warning("Invalid workflow run favorite %s", run_id)
        return False

    def _include_favorite(self, run_id: str, run: dict[str, Any]) -> dict[str, Any]:
        result = dict(run)
        result["favorite"] = self._is_favorite(run_id)
        return result


__all__ = ["RunWorkflowService"]
