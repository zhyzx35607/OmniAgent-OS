"""Local HTTP application for the folder-task page and run API."""

from __future__ import annotations

import json
import mimetypes
import re
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path, PurePosixPath
from threading import RLock
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from ..artifact_store import ArtifactStoreError
from ..batch_jobs import BatchJobService
from ..batch_workflow_runs import BatchWorkflowRunService
from ..delivery_bundles import bundle_filename, create_delivery_bundle
from ..folder_inbox import FolderInboxService
from ..folder_inbox_ui import WEB_ROOT as FOLDER_INBOX_WEB_ROOT
from ..policy import Policy
from ..result_compare.core import ComparisonStore
from ..result_compare.report import render_html
from ..run_comparison import (
    RunComparisonStore,
    render_run_logs_json,
    render_run_logs_markdown,
)
from ..run_comparison.report import render_run_comparison_report
from ..run_output_gallery import ArtifactViewer
from ..run_replay.runner import run_timeline
from ..run_reports import render_handoff_report, render_run_report
from ..run_rerun import is_sensitive_input_name, relate_run_history, resolve_source_run
from ..run_to_workflow import RunWorkflowDefinition, create_recipe_from_run
from ..run_to_workflow.service import RunWorkflowService
from ..submission import open_artifact
from ..table_runs_ui import WEB_ROOT as TABLE_RUNS_WEB_ROOT
from ..task_apps import TaskApp, TaskAppStore
from ..task_recipes import TaskRecipe, TaskRecipeStore, submit_recipe
from ..trace import EventLedger
from ..workflow_forms import WorkflowForm, WorkflowFormStore, map_form_values
from ..workflow_forms_ui import WEB_ROOT as WORKFLOW_FORMS_WEB_ROOT
from ..workflow_input_presets import WorkflowInputPresetStore
from ..workflow_template_library import WorkflowTemplate, WorkflowTemplateStore
from ..workflow_webhook_trigger import WorkflowWebhookRunner
from .manager import FolderTaskManager

WEB_ROOT = Path(__file__).with_name("web")
MAX_REQUEST_BYTES = 36 * 1024 * 1024
_WORKFLOW_TEMPLATE_STORE_LOCK = RLock()


def _run_timestamp(value: object) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return 0.0


class FolderTaskHandler(BaseHTTPRequestHandler):
    manager: FolderTaskManager
    batch_jobs: BatchJobService
    table_runs: BatchWorkflowRunService
    folder_inbox: FolderInboxService

    def _json(self, value: object, status: int = 200) -> None:
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, message: str, status: int) -> None:
        self._json({"error": message}, status)

    def _send_run_report(
        self,
        run: dict[str, object],
        report_format: str,
        displayed_steps: list[dict[str, Any]] | None = None,
    ) -> None:
        if report_format == "markdown" and displayed_steps is not None:
            content = render_run_report(
                run, report_format, displayed_steps=displayed_steps
            )
        else:
            content = render_run_report(run, report_format)
        body = content.encode("utf-8")
        extension = "md" if report_format == "markdown" else "html"
        media_type = "text/markdown" if report_format == "markdown" else "text/html"
        filename = f"workflow-run-{run['run_id']}.{extension}"
        self.send_response(200)
        self.send_header("Content-Type", f"{media_type}; charset=utf-8")
        self.send_header(
            "Content-Disposition",
            f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_handoff_report(self, run_id: str, content: str) -> None:
        body = content.encode("utf-8")
        filename = f"workflow-run-{run_id}-handoff.md"
        self.send_response(200)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header(
            "Content-Disposition",
            f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _run_log_filters(
        self, query: dict[str, list[str]]
    ) -> dict[str, Any] | None:
        status_values = query.get("status", [])
        if len(status_values) > 1:
            self._error("status 筛选条件只能提供一次。", 400)
            return None
        level_values = query.get("level", [])
        if len(level_values) > 1:
            self._error("level 筛选条件只能提供一次。", 400)
            return None
        level = level_values[0] if level_values else None
        if level is not None and level not in {"error", "warning", "info"}:
            self._error("level 必须是 error、warning 或 info。", 400)
            return None
        return {
            "step_ids": query.get("step", []),
            "status": (status_values[0] or None) if status_values else None,
            "keywords": query.get("keyword", []),
            "level": level,
        }

    def _send_run_comparison_report(self, comparison: dict[str, Any]) -> None:
        content = render_run_comparison_report(comparison)
        body = content.encode("utf-8")
        left_id = comparison["left"]["run_id"]
        right_id = comparison["right"]["run_id"]
        filename = f"workflow-run-comparison-{left_id}-{right_id}.md"
        self.send_response(200)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header(
            "Content-Disposition",
            f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _comparison_from_query(self, query_string: str) -> dict[str, Any] | None:
        query = parse_qs(query_string, keep_blank_values=True)
        left_values = query.get("left", [])
        right_values = query.get("right", [])
        if len(left_values) != 1 or len(right_values) != 1:
            self._error("请提供唯一的 left 和 right 运行 ID。", 400)
            return None
        left_run_id, right_run_id = left_values[0], right_values[0]
        if not re.fullmatch(r"[a-f0-9]{32}", left_run_id) or not re.fullmatch(
            r"[a-f0-9]{32}", right_run_id
        ):
            self._error("运行 ID 格式无效。", 400)
            return None
        try:
            return self._run_workflow_store().compare(left_run_id, right_run_id)
        except (FileNotFoundError, KeyError):
            self._error("未找到此工作流运行。", 404)
        except ValueError as error:
            if "was not found" in str(error):
                self._error("未找到此工作流运行。", 404)
            else:
                self._error(str(error), 409)
        return None

    def _body(self) -> object:
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("请求长度无效。") from error
        if content_length < 0 or content_length > MAX_REQUEST_BYTES:
            raise ValueError("请求内容超过 36 MiB。")
        return json.loads(self.rfile.read(content_length))

    def _task_app_store(self) -> TaskAppStore:
        return TaskAppStore(self.manager.root / "task-apps")

    def _task_recipe_store(self) -> TaskRecipeStore:
        return TaskRecipeStore(self.manager.root / "task-recipes")

    def _workflow_form_store(self) -> WorkflowFormStore:
        return WorkflowFormStore(self.manager.root / "workflow-forms")

    def _workflow_input_preset_store(self) -> WorkflowInputPresetStore:
        return WorkflowInputPresetStore(self.manager.root / "workflow-input-presets")

    def _workflow_template_store(self) -> WorkflowTemplateStore:
        with _WORKFLOW_TEMPLATE_STORE_LOCK:
            store = WorkflowTemplateStore(self.manager.root / "workflow-templates")
            examples_root = Path(__file__).resolve().parents[3] / "examples"
            packaged_templates = resources.files(
                "omniagent.workflow_template_library"
            ).joinpath("templates")
            for filename, relative_path, template_id in (
                (
                    "local-human-input-template.json",
                    "human_input/local-human-input-template.json",
                    "local-human-input",
                ),
                (
                    "local-text-template.json",
                    "batch_workflow_runs/local-text-template.json",
                    "batch-local-text",
                ),
            ):
                if not (store.templates / f"{template_id}.json").exists():
                    packaged_template = packaged_templates.joinpath(filename)
                    example = examples_root / relative_path
                    if packaged_template.is_file():
                        template_data = packaged_template.read_text(encoding="utf-8")
                    elif example.is_file():
                        template_data = example.read_text(encoding="utf-8")
                    else:
                        continue
                    store.save(WorkflowTemplate.from_dict(json.loads(template_data)))
            return store

    def _workflow_schedule_store(self):
        from ..workflow_schedules import WorkflowScheduleStore

        return WorkflowScheduleStore(self.manager.root / "workflow-schedules.sqlite")

    def _workflow_schedule_runner(self):
        from ..workflow_schedules import WorkflowScheduleRunner

        runner = getattr(self, "workflow_schedule_runner", None)
        return runner or WorkflowScheduleRunner(self.manager.root)

    def _workflow_webhook_runner(self) -> WorkflowWebhookRunner:
        runner = getattr(self, "workflow_webhook_runner", None)
        return runner or WorkflowWebhookRunner(self.manager.root)

    def _choose_folder_inbox_directory(self) -> None:
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc.lower() != self.headers.get("Host", "").lower():
            self._error("只能从本机工作区页面打开目录选择窗口。", 403)
            return

        initial_directory = None
        config = self.folder_inbox.get_config()
        if config is not None:
            configured_directory = Path(config["directory"])
            if configured_directory.is_dir():
                initial_directory = str(configured_directory)

        try:
            import tkinter as tk
            from tkinter import TclError, filedialog
        except ImportError:
            self._error("当前环境无法打开本地目录选择窗口，请手动输入文件夹路径。", 409)
            return

        try:
            root = tk.Tk()
            root.withdraw()
            try:
                directory = filedialog.askdirectory(
                    parent=root,
                    title="选择文件收件文件夹",
                    initialdir=initial_directory,
                    mustexist=True,
                )
            finally:
                root.destroy()
        except (OSError, RuntimeError, TclError):
            self._error("当前环境无法打开本地目录选择窗口，请手动输入文件夹路径。", 409)
            return

        if not directory:
            self._json({"directory": None, "cancelled": True})
            return
        self._json({"directory": str(Path(directory).expanduser().resolve()), "cancelled": False})

    def _batch_service(self) -> BatchJobService:
        return self.batch_jobs

    def _comparison_store(self) -> ComparisonStore:
        return ComparisonStore(self.manager.root, self.manager)

    def _run_workflow_store(self) -> RunComparisonStore:
        return RunComparisonStore(
            self.manager.root / "run-replay",
            self.manager.root / "run-replay-artifacts",
        )

    def _run_workflow_service(self) -> RunWorkflowService:
        service = getattr(self, "run_workflow_service", None)
        return service or RunWorkflowService(self.manager.root)

    def _run_detail(self, run_id: str) -> dict[str, object]:
        try:
            run = self.manager.get_run(run_id)
        except KeyError:
            run = self._recipe_run_detail(run_id)
        declared = run.get("declared_artifacts", [])
        declarations = {
            item.get("path"): item
            for item in declared
            if isinstance(item, dict) and isinstance(item.get("path"), str)
        }
        artifacts = ArtifactViewer(self.manager).list_artifacts(run_id)
        generated_paths: set[str] = set()
        for artifact in artifacts:
            artifact_id = artifact["artifact_id"]
            artifact["id"] = artifact_id
            artifact["status"] = "completed"
            artifact["preview_url"] = f"/api/runs/{run_id}/artifacts/{artifact_id}/preview"
            artifact["download_url"] = f"/api/runs/{run_id}/artifacts/{artifact_id}/download"
            path = artifact.get("path")
            declaration = declarations.get(path)
            if declaration is not None:
                generated_paths.add(path)
                artifact["display_name"] = declaration.get("display_name") or artifact["name"]
                artifact["source_step"] = declaration.get("source_step") or artifact.get(
                    "source_step", "未记录"
                )
                source_step_name = declaration.get("source_step_name")
                if source_step_name:
                    artifact["source_step_name"] = source_step_name

        for path, declaration in declarations.items():
            if path in generated_paths:
                continue
            name = PurePosixPath(path).name
            artifacts.append(
                {
                    "artifact_id": None,
                    "name": name,
                    "path": path,
                    "display_name": declaration.get("display_name") or name,
                    "source_step": declaration.get("source_step") or "未记录",
                    "source_step_name": declaration.get("source_step_name"),
                    "size": None,
                    "status": "missing",
                }
            )
        run["artifacts"] = artifacts
        return run

    def _workflow_schedule_sources(self) -> dict[str, dict[str, object]]:
        sources: dict[str, dict[str, object]] = {}
        for schedule in self._workflow_schedule_store().list():
            for record in schedule["history"]:
                trigger = record.get("trigger", "scheduled")
                sources[record["run_id"]] = {
                    "schedule_id": schedule["id"],
                    "schedule_name": schedule["workflow_name"],
                    "workflow_id": schedule["workflow_id"],
                    "source": "定时计划",
                    "trigger": trigger,
                    "planned_at": record["planned_at"],
                    "timezone": schedule["timezone"],
                    "finished_at": record.get("finished_at"),
                    "result_url": record.get("output_url"),
                    "error": record.get("error"),
                    "status": record.get("status"),
                    "inputs": schedule["values"],
                }
        recipe_names = {
            recipe.id: recipe.name for recipe in self._task_recipe_store().list()
        }
        for event in EventLedger(
            self.manager.root / "task-recipe-traces.sqlite"
        ).events():
            if event.kind != "run.submitted":
                continue
            schedule_id = event.payload.get("workflow_schedule_id")
            if not isinstance(schedule_id, str) or not schedule_id:
                continue
            source = sources.get(event.run_id)
            if source is not None:
                # The schedule may have been edited since this run was submitted.
                # Keep the immutable input snapshot recorded with the run.
                source["inputs"] = event.payload.get("schedule_values", {})
                continue
            recipe_id = event.payload.get("task_recipe_id")
            sources[event.run_id] = {
                "schedule_id": schedule_id,
                "schedule_name": recipe_names.get(recipe_id, "定时工作流"),
                "workflow_id": recipe_id,
                "source": "定时计划",
                "trigger": event.payload.get("workflow_schedule_trigger", "scheduled"),
                "planned_at": event.payload.get("workflow_schedule_planned_at"),
                "inputs": event.payload.get("schedule_values", {}),
            }
        return sources

    def _recipe_run_detail(
        self,
        run_id: str,
        recipe: TaskRecipe | None = None,
        schedule_source: dict[str, object] | None = None,
    ) -> dict[str, object]:
        store = self._task_recipe_store()
        webhook_source: tuple[dict[str, object], dict[str, object]] | None = None
        if recipe is None:
            recipe = next(
                (
                    item
                    for item in store.list()
                    if any(record["run_id"] == run_id for record in store.run_history(item.id))
                ),
                None,
            )
        if recipe is None:
            for schedule in self._workflow_schedule_store().list():
                if any(record["run_id"] == run_id for record in schedule["history"]):
                    try:
                        recipe = store.get(schedule["workflow_id"])
                    except (FileNotFoundError, KeyError):
                        continue
                    break
        for webhook in self._workflow_webhook_runner().store.list():
            webhook_record = next(
                (
                    item
                    for item in webhook["history"]
                    if item.get("run_id") == run_id
                ),
                None,
            )
            if webhook_record is None:
                continue
            if recipe is None:
                try:
                    recipe = store.get(webhook["workflow_id"])
                except (FileNotFoundError, KeyError):
                    continue
            webhook_source = (webhook, webhook_record)
            break
        if recipe is None:
            raise KeyError(run_id)
        events = EventLedger(self.manager.root / "task-recipe-traces.sqlite").events(run_id)
        submitted = next(
            (event for event in events if event.kind == "run.submitted"), None
        )
        completed = next(
            (event for event in reversed(events) if event.kind == "run.completed"), None
        )
        failed = next((event for event in reversed(events) if event.kind == "run.failed"), None)
        output = next((event for event in reversed(events) if event.kind == "llm.completed"), None)
        status = "completed" if completed else "failed" if failed else "running"
        result: dict[str, object] = {
            "run_id": run_id,
            "status": status,
            "execution": "task-recipe",
            # Task-recipe runs are exposed in the same aggregate run list as
            # folder-task runs, but their state is owned by the recipe store.
            # Keep the common run shape explicit and treat them as unmarked.
            "favorite": False,
            "workflow_id": recipe.id,
            "workflow_name": recipe.name,
            "output": output.payload.get("output", "") if output else "",
            "task_url": f"/api/runs/{run_id}",
        }
        if submitted is not None:
            result["created_at"] = datetime.fromtimestamp(
                submitted.timestamp
            ).astimezone().isoformat(timespec="seconds")
        history = relate_run_history(store.run_history(recipe.id))
        record = next(
            (
                item
                for item in history
                if item.get("run_id") == run_id
            ),
            None,
        )
        if record is not None and "inputs" in record:
            result["inputs"] = record["inputs"]
        if record is not None and record.get("status") in {"completed", "failed"}:
            result["status"] = record["status"]
        if record is not None:
            for key in (
                "source_run_id", "replay_run_ids", "input_differences", "sensitive_input_names"
            ):
                if key in record:
                    result[key] = record[key]
            result.setdefault("replay_run_ids", [])
        if webhook_source is not None:
            webhook, webhook_record = webhook_source
            result.update(
                {
                    "source": "工作流触发链接",
                    "webhook_id": webhook["id"],
                    "status": webhook_record["status"],
                    "created_at": webhook_record["received_at"],
                    "inputs": webhook_record["values"],
                }
            )
            if webhook_record.get("error"):
                result["error"] = webhook_record["error"]
        source = (
            self._workflow_schedule_sources().get(run_id, {})
            if schedule_source is None
            else schedule_source
        )
        result.update(source)
        if failed:
            if webhook_source is None or not webhook_source[1].get("error"):
                result["error"] = failed.payload.get("error_type", "execution_failed")
        if completed:
            result["result_url"] = f"/api/task-recipes/{recipe.id}/runs/{run_id}/artifact"
            result["documents"] = [
                {
                    "id": "result",
                    "path": recipe.name,
                    "status": "succeeded",
                    "output": result["output"],
                    "result_url": result["result_url"],
                }
            ]
        return result

    def _task_recipe_history(self, recipe_id: str) -> list[dict[str, object]]:
        history = relate_run_history(
            self._task_recipe_store().run_history(recipe_id)
        )
        for record in history:
            record["artifact_url"] = (
                f"/api/task-recipes/{recipe_id}/runs/{record['run_id']}/artifact"
                if record.get("status") == "completed"
                else None
            )
        return history

    def _recipe_artifact_response(self, recipe_id: str, run_id: str) -> None:
        try:
            records = [
                record
                for record in self._task_recipe_store().run_history(recipe_id)
                if record.get("run_id") == run_id and record.get("status") == "completed"
            ]
            if not records:
                self._error("completed recipe run not found", 404)
                return
            events = EventLedger(self.manager.root / "task-recipe-traces.sqlite").events(run_id)
            completion = next(
                (event for event in reversed(events) if event.kind == "run.completed"), None
            )
            artifacts = completion.payload.get("artifacts", []) if completion else []
            reference = next(
                (item.get("reference", item) for item in artifacts if isinstance(item, dict)),
                None,
            )
            if not isinstance(reference, dict) or "digest" not in reference:
                self._error("recipe run has no output artifact", 404)
                return
            content = open_artifact(
                reference,
                self.manager.root / "task-recipe-artifacts",
                authorized_runs=[run_id],
            )
        except (ArtifactStoreError, KeyError, OSError, ValueError, json.JSONDecodeError):
            self._error("recipe run artifact could not be opened", 404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header(
            "Content-Disposition",
            f"attachment; filename*=UTF-8''{quote('recipe-' + run_id + '.txt', safe='')}",
        )
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _task_app_history(self, app_id: str) -> list[dict[str, object]]:
        history = self._task_app_store().run_history(app_id)
        for record in history:
            record["artifact_url"] = (
                f"/api/task-apps/{app_id}/runs/{record['run_id']}/artifact"
                if record.get("status") == "completed" and record.get("artifacts")
                else None
            )
        return history

    def _artifact_response(self, app_id: str, run_id: str) -> None:
        try:
            matches = [
                record
                for record in self._task_app_store().run_history(app_id)
                if record.get("run_id") == run_id and record.get("status") == "completed"
            ]
        except (KeyError, OSError, json.JSONDecodeError, ValueError):
            self._error("task app run not found", 404)
            return
        if not matches:
            self._error("completed task app run not found", 404)
            return
        artifacts = matches[-1].get("artifacts", [])
        if not isinstance(artifacts, list):
            self._error("task app run has no output artifact", 404)
            return
        reference = next(
            (item.get("reference", item) for item in artifacts if isinstance(item, dict)),
            None,
        )
        if not isinstance(reference, dict) or "digest" not in reference:
            self._error("task app run has no output artifact", 404)
            return
        try:
            content = open_artifact(
                reference,
                self.manager.root / "task-app-artifacts",
                authorized_runs=[run_id],
            )
        except (ArtifactStoreError, KeyError, ValueError):
            self._error("task app output artifact could not be opened", 404)
            return
        body = content
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header(
            "Content-Disposition",
            f"attachment; filename*=UTF-8''{quote('task-app-' + run_id + '.txt', safe='')}",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _static(self, path: str) -> None:
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if path in {"/", "/home"}:
            file_path = WEB_ROOT / "home.html"
        elif re.fullmatch(r"/workflow-forms/[A-Za-z0-9_-]+", path):
            file_path = WORKFLOW_FORMS_WEB_ROOT / "launch.html"
        elif re.fullmatch(r"/workflow-forms/[A-Za-z0-9_-]+/configure", path):
            file_path = WORKFLOW_FORMS_WEB_ROOT / "configure.html"
        elif path.startswith("/workflow-forms/assets/"):
            name = path.removeprefix("/workflow-forms/assets/")
            if name not in {"launch.js", "configure.js", "workflow-forms.css"}:
                self._error("未找到请求的界面资源。", 404)
                return
            file_path = WORKFLOW_FORMS_WEB_ROOT / name
        elif path in {"/workflow-schedules", "/workflow-schedules/"}:
            file_path = WEB_ROOT / "workflow-schedules.html"
        elif path.startswith("/workflow-schedules/assets/"):
            name = path.removeprefix("/workflow-schedules/assets/")
            if name not in {"workflow-schedules.js", "workflow-schedules.css"}:
                self._error("未找到请求的界面资源。", 404)
                return
            file_path = WEB_ROOT / name
        elif path in {"/workflow-templates", "/workflow-templates/"}:
            file_path = WEB_ROOT / "workflow-templates.html"
        elif path.startswith("/workflow-templates/assets/"):
            name = path.removeprefix("/workflow-templates/assets/")
            if name not in {"workflow-templates.js", "workflow-templates.css"}:
                self._error("未找到请求的界面资源。", 404)
                return
            file_path = WEB_ROOT / name
        elif path in {"/workflow-webhook-triggers", "/workflow-webhook-triggers/"}:
            file_path = WEB_ROOT / "workflow-webhook-triggers.html"
        elif path.startswith("/workflow-webhook-triggers/assets/"):
            name = path.removeprefix("/workflow-webhook-triggers/assets/")
            if name not in {"workflow-webhook-triggers.js", "workflow-webhook-triggers.css"}:
                self._error("未找到请求的界面资源。", 404)
                return
            file_path = WEB_ROOT / name
        elif path in {"/folder-inbox", "/folder-inbox/"}:
            file_path = FOLDER_INBOX_WEB_ROOT / "index.html"
        elif path.startswith("/folder-inbox/assets/"):
            name = path.removeprefix("/folder-inbox/assets/")
            if name not in {"folder-inbox.js", "folder-inbox.css"}:
                self._error("未找到请求的界面资源。", 404)
                return
            file_path = FOLDER_INBOX_WEB_ROOT / name
        elif path in {"/folder-tasks", "/folder-tasks/"}:
            file_path = WEB_ROOT / "index.html"
        elif path in {"/run-artifacts", "/run-artifacts/"}:
            file_path = WEB_ROOT / "run-artifacts.html"
        elif path in {"/run-replay", "/run-replay/"} or re.fullmatch(
            r"/run-replay/[a-f0-9]{32}/?", path
        ):
            file_path = WEB_ROOT / "run-replay.html"
        elif path in {"/run-workflows", "/run-workflows/"} or re.fullmatch(
            r"/run-workflows/[A-Za-z0-9_-]+/?", path
        ):
            file_path = WEB_ROOT / "run-workflows.html"
        elif path.startswith("/run-workflows/assets/"):
            name = path.removeprefix("/run-workflows/assets/")
            if name not in {"run-workflows.js", "run-to-workflow.css"}:
                self._error("未找到请求的界面资源。", 404)
                return
            file_path = WEB_ROOT / name
        elif path.startswith("/run-replay/assets/"):
            name = path.removeprefix("/run-replay/assets/")
            if name not in {"run-replay.js", "run-to-workflow.css"}:
                self._error("未找到请求的界面资源。", 404)
                return
            file_path = WEB_ROOT / name
        elif path.startswith("/run-artifacts/assets/"):
            name = path.removeprefix("/run-artifacts/assets/")
            if name not in {"run-artifacts.js", "run-artifacts.css"}:
                self._error("未找到请求的界面资源。", 404)
                return
            file_path = WEB_ROOT / name
        elif path in {"/batch-jobs", "/batch-jobs/"}:
            file_path = WEB_ROOT / "batch.html"
        elif path == "/batch-jobs/assets/batch.js":
            file_path = WEB_ROOT / "batch.js"
        elif path == "/batch-jobs/assets/batch.css":
            file_path = WEB_ROOT / "batch.css"
        elif path in {"/table-runs", "/table-runs/"}:
            file_path = TABLE_RUNS_WEB_ROOT / "index.html"
        elif path.startswith("/table-runs/assets/"):
            name = path.removeprefix("/table-runs/assets/")
            if name not in {"table-runs.js", "table-runs.css"}:
                self._error("未找到请求的界面资源。", 404)
                return
            file_path = TABLE_RUNS_WEB_ROOT / name
        elif path.startswith("/folder-tasks/assets/"):
            name = path.removeprefix("/folder-tasks/assets/")
            if name not in {
                "app.js", "clarifications.js", "inbox.js", "result_compare.js", "styles.css"
            }:
                self._error("未找到请求的界面资源。", 404)
                return
            file_path = WEB_ROOT / name
        else:
            self._error("未找到请求的页面或资源。", 404)
            return
        try:
            body = file_path.read_bytes()
        except OSError:
            self._error("文件任务界面资源不可用。", 404)
            return
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {"application/javascript"}:
            content_type += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed_url = urlsplit(self.path)
        path = parsed_url.path
        if path == "/api/workflow-templates":
            try:
                templates = [
                    template.to_dict()
                    for template in self._workflow_template_store().list()
                ]
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 409)
                return
            self._json({"templates": templates})
            return
        template_export_match = re.fullmatch(
            r"/api/workflow-templates/([A-Za-z0-9_-]+)/export", path
        )
        if template_export_match:
            template_id = template_export_match.group(1)
            try:
                template = self._workflow_template_store().get(template_id)
            except KeyError:
                self._error("未找到此工作流模板。", 404)
                return
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 409)
                return
            body = json.dumps(
                template.to_dict(), ensure_ascii=False, indent=2
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header(
                "Content-Disposition",
                "attachment; filename*=UTF-8''"
                + quote(f"workflow-template-{template_id}.json", safe=""),
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/run-workflows":
            workflows = [
                definition.to_dict()
                for definition in self._run_workflow_service().definitions.list()
            ]
            self._json({"workflows": workflows})
            return
        if path == "/api/run-workflows/runs":
            query = parse_qs(parsed_url.query, keep_blank_values=True)
            favorite_values = query.get("favorite")
            favorite = None
            if favorite_values is not None:
                if len(favorite_values) != 1 or favorite_values[0] not in {"true", "false"}:
                    self._error("favorite 必须是 true 或 false。", 400)
                    return
                favorite = favorite_values[0] == "true"
            self._json({"runs": self._run_workflow_service().list_runs(favorite)})
            return
        workflow_match = re.fullmatch(r"/api/run-workflows/([A-Za-z0-9_-]+)", path)
        if workflow_match:
            try:
                workflow = self._run_workflow_service().definitions.get(
                    workflow_match.group(1)
                )
            except KeyError:
                self._error("未找到此工作流。", 404)
                return
            self._json({"workflow": workflow.to_dict()})
            return
        progress_match = re.fullmatch(
            r"/api/run-workflows/runs/([a-f0-9]{32})/progress", path
        )
        if progress_match:
            try:
                run = self._run_workflow_service().progress(progress_match.group(1))
            except KeyError:
                self._error("未找到此工作流运行。", 404)
                return
            except ValueError as error:
                self._error(str(error), 409)
                return
            self._json({"run": run})
            return
        run_logs_match = re.fullmatch(
            r"/api/run-replay/([a-f0-9]{32})/logs(?:\.(json|md))?", path
        )
        if run_logs_match:
            run_id, extension = run_logs_match.groups()
            query = parse_qs(parsed_url.query, keep_blank_values=True)
            filters = self._run_log_filters(query)
            if filters is None:
                return
            try:
                result = self._run_workflow_store().filter_run_logs(
                    run_id, **filters
                )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流运行。", 404)
                return
            except ValueError as error:
                if str(error) == f"saved run {run_id} was not found":
                    self._error("未找到此工作流运行。", 404)
                else:
                    self._error(str(error), 409)
                return
            except OSError as error:
                self._error(str(error), 409)
                return

            if extension is None:
                self._json(result)
                return
            if extension == "json":
                content = render_run_logs_json(result)
                media_type = "application/json"
            else:
                content = render_run_logs_markdown(result)
                media_type = "text/markdown"
            body = content.encode("utf-8")
            filename = quote(
                f"workflow-run-{run_id}-logs.{extension}", safe=""
            )
            self.send_response(200)
            self.send_header("Content-Type", f"{media_type}; charset=utf-8")
            self.send_header(
                "Content-Disposition",
                f"attachment; filename*=UTF-8''{filename}",
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        handoff_match = re.fullmatch(
            r"/api/run-replay/([a-f0-9]{32})/handoff\.md", path
        )
        if handoff_match:
            run_id = handoff_match.group(1)
            service = self._run_workflow_service()
            try:
                run = service.detail(run_id)
            except KeyError:
                self._error("未找到此工作流运行。", 404)
                return
            except ValueError as error:
                self._error(str(error), 409)
                return

            timeline = None
            try:
                timeline = run_timeline(
                    run_id,
                    runs=self.manager.root / "run-replay",
                )
            except ValueError as error:
                if str(error) != f"saved run {run_id} was not found":
                    self._error(str(error), 409)
                    return
            except OSError as error:
                self._error(str(error), 409)
                return

            try:
                content = render_handoff_report(
                    run,
                    timeline,
                    artifacts_root=self.manager.root / "run-replay-artifacts",
                )
            except ValueError as error:
                self._error(str(error), 409)
                return
            self._send_handoff_report(run_id, content)
            return
        report_match = re.fullmatch(
            r"/api/run-replay/([a-f0-9]{32})/report\.(md|html)", path
        )
        if report_match:
            run_id, extension = report_match.groups()
            displayed_steps = None
            if extension == "md":
                query = parse_qs(parsed_url.query, keep_blank_values=True)
                recognized_filters = {"step", "status", "keyword", "level"}
                if recognized_filters.intersection(query):
                    filters = self._run_log_filters(query)
                    if filters is None:
                        return
                    try:
                        filtered_logs = self._run_workflow_store().filter_run_logs(
                            run_id, **filters
                        )
                    except (FileNotFoundError, KeyError):
                        self._error("未找到此工作流运行。", 404)
                        return
                    except ValueError as error:
                        if str(error) == f"saved run {run_id} was not found":
                            self._error("未找到此工作流运行。", 404)
                        else:
                            self._error(str(error), 409)
                        return
                    except OSError as error:
                        self._error(str(error), 409)
                        return
                    displayed_steps = filtered_logs.get("steps", [])
            try:
                run = self._run_workflow_service().detail(run_id)
            except KeyError:
                self._error("未找到此工作流运行。", 404)
                return
            except ValueError as error:
                self._error(str(error), 409)
                return
            self._send_run_report(
                run,
                "markdown" if extension == "md" else "html",
                displayed_steps,
            )
            return
        if path == "/api/run-replay/compare/report.md":
            comparison = self._comparison_from_query(parsed_url.query)
            if comparison is None:
                return
            self._send_run_comparison_report(comparison)
            return
        if path == "/api/run-replay/compare":
            comparison = self._comparison_from_query(parsed_url.query)
            if comparison is None:
                return
            self._json({"comparison": comparison})
            return
        replay_match = re.fullmatch(r"/api/run-replay/([a-f0-9]{32})", path)
        if replay_match:
            try:
                run = self._run_workflow_service().detail(replay_match.group(1))
            except KeyError:
                self._error("未找到此工作流运行。", 404)
                return
            except ValueError as error:
                self._error(str(error), 409)
                return
            self._json(run)
            return
        if path == "/api/workflow-webhooks":
            store = self._workflow_webhook_runner().store
            self._json({
                "webhooks": store.list(),
                "workflows": [
                    recipe.to_dict() for recipe in self._task_recipe_store().list()
                ],
            })
            return
        if path == "/api/runs":
            query = parse_qs(parsed_url.query, keep_blank_values=True)
            # ``favorite=true`` is the documented opt-in filter.  Other
            # values retain the existing unfiltered list behavior so adding
            # unrelated query parameters remains backwards compatible.
            favorites_only = query.get("favorite") == ["true"]
            schedule_sources = self._workflow_schedule_sources()
            runs: list[dict[str, object]] = []
            included_run_ids: set[str] = set()
            for run in self.manager.list_runs():
                included_run_ids.add(run["run_id"])
                runs.append(
                    {
                        "run_id": run["run_id"],
                        "status": run["status"],
                        "execution": run.get("execution", "agent"),
                        "created_at": run.get("created_at"),
                        "task_url": f"/api/runs/{run['run_id']}",
                        "document_count": len(run.get("documents", [])),
                        "favorite": run.get("favorite") is True,
                    }
                )

            recipe_store = self._task_recipe_store()
            for recipe in recipe_store.list():
                for record in recipe_store.run_history(recipe.id):
                    run_id = record["run_id"]
                    run = self._recipe_run_detail(
                        run_id,
                        recipe,
                        schedule_sources.get(run_id, {}),
                    )
                    run.setdefault("created_at", record.get("created_at"))
                    runs.append(run)
                    included_run_ids.add(run_id)
            for run_id, source in schedule_sources.items():
                if run_id in included_run_ids:
                    continue
                workflow_id = source.get("workflow_id")
                if not isinstance(workflow_id, str):
                    continue
                try:
                    recipe = recipe_store.get(workflow_id)
                except (FileNotFoundError, KeyError):
                    continue
                run = self._recipe_run_detail(run_id, recipe, source)
                runs.append(run)
            if favorites_only:
                runs = [run for run in runs if run.get("favorite") is True]
            runs.sort(key=lambda run: _run_timestamp(run.get("created_at")), reverse=True)
            self._json({"runs": runs})
            return
        if path == "/api/folder-inbox":
            self._json(self.folder_inbox.status())
            return
        if path == "/api/folder-inbox/workflows":
            self._json({"workflows": self.folder_inbox.workflows()})
            return
        form_match = re.fullmatch(r"/api/workflow-forms/([A-Za-z0-9_-]+)", path)
        if form_match:
            workflow_id = form_match.group(1)
            try:
                self._task_recipe_store().get(workflow_id)
                form = self._workflow_form_store().get(workflow_id)
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流填写表单。", 404)
                return
            except ValueError as error:
                self._error(str(error), 409)
                return
            self._json({"form": form.to_dict()})
            return
        preset_match = re.fullmatch(
            r"/api/workflow-input-presets/([A-Za-z0-9_-]+)", path
        )
        if preset_match:
            workflow_id = preset_match.group(1)
            try:
                self._task_recipe_store().get(workflow_id)
                presets = self._workflow_input_preset_store().list(workflow_id)
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except ValueError as error:
                self._error(str(error), 400)
                return
            self._json({"presets": presets})
            return
        if path == "/api/workflow-schedules":
            store = self._workflow_schedule_store()
            self._json({
                "schedules": store.list(),
                "workflows": [recipe.to_dict() for recipe in self._task_recipe_store().list()],
            })
            return
        schedule_match = re.fullmatch(r"/api/workflow-schedules/([A-Za-z0-9_-]+)", path)
        if schedule_match:
            try:
                self._json(self._workflow_schedule_store().get(schedule_match.group(1)))
            except (FileNotFoundError, KeyError):
                self._error("未找到此定时任务。", 404)
            return
        if path == "/api/batch-jobs/workflows":
            self._json({"workflows": self._batch_service().workflows()})
            return
        if path == "/api/table-runs/workflows":
            self._json({"workflows": self.table_runs.workflows()})
            return
        if path == "/api/table-runs/batches":
            self._json({"batches": self.table_runs.list()})
            return
        table_export_match = re.fullmatch(
            r"/api/table-runs/batches/([a-f0-9]{32})/export\.csv", path
        )
        if table_export_match:
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            fields = query.get("fields")
            if fields is not None:
                fields = [field for field in fields if field]
            try:
                body = self.table_runs.export_csv(table_export_match.group(1), fields)
            except (FileNotFoundError, KeyError):
                self._error("未找到此表格运行。", 404)
                return
            except ValueError as error:
                self._error(str(error), 400)
                return
            body = body.encode("utf-8-sig")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header(
                "Content-Disposition",
                "attachment; filename*=UTF-8''"
                + quote(f"table-runs-{table_export_match.group(1)}.csv", safe=""),
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        table_batch_match = re.fullmatch(r"/api/table-runs/batches/([a-f0-9]{32})", path)
        if table_batch_match:
            try:
                self._json(self.table_runs.get(table_batch_match.group(1)))
            except (FileNotFoundError, KeyError, ValueError):
                self._error("未找到此表格运行。", 404)
            return
        if path == "/api/batch-jobs":
            self._json({"batches": self._batch_service().list()})
            return
        batch_export_match = re.fullmatch(r"/api/batch-jobs/([a-f0-9]{32})/export\.csv", path)
        if batch_export_match:
            try:
                body = self._batch_service().export_csv(
                    batch_export_match.group(1)
                ).encode("utf-8-sig")
            except (FileNotFoundError, ValueError):
                self._error("未找到此批次。", 404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header(
                "Content-Disposition",
                "attachment; filename*=UTF-8''"
                + quote(f"batch-{batch_export_match.group(1)}.csv", safe=""),
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        batch_match = re.fullmatch(r"/api/batch-jobs/([a-f0-9]{32})", path)
        if batch_match:
            try:
                self._json(self._batch_service().get(batch_match.group(1)))
            except (FileNotFoundError, ValueError):
                self._error("未找到此批次。", 404)
            return
        if path == "/api/result-comparisons/runs":
            self._json({"runs": self._comparison_store().list_runs()})
            return
        if path == "/api/result-comparisons":
            self._json({"comparisons": self._comparison_store().list_comparisons()})
            return
        comparison_match = re.fullmatch(
            r"/api/result-comparisons/([a-f0-9]+)(/export)?", path
        )
        if comparison_match:
            comparison_id, export = comparison_match.groups()
            try:
                comparison = self._comparison_store().get(comparison_id)
            except KeyError:
                self._error("comparison not found", 404)
                return
            if export:
                body = render_html(comparison).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename*=UTF-8''"
                    + quote(f"comparison-{comparison_id}.html", safe=""),
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._json(comparison)
            return
        if path == "/api/task-recipes":
            store = self._task_recipe_store()
            self._json({
                "recipes": [
                    {
                        **recipe.to_dict(),
                        "run_count": len(store.run_history(recipe.id)),
                    }
                    for recipe in store.list()
                ]
            })
            return
        recipe_artifact_match = re.fullmatch(
            r"/api/task-recipes/([A-Za-z0-9_-]+)/runs/([a-f0-9]+)/artifact", path
        )
        if recipe_artifact_match:
            self._recipe_artifact_response(*recipe_artifact_match.groups())
            return
        recipe_match = re.fullmatch(r"/api/task-recipes/([A-Za-z0-9_-]+)", path)
        if recipe_match:
            recipe_id = recipe_match.group(1)
            try:
                recipe = self._task_recipe_store().get(recipe_id)
                self._json(
                    {
                        "recipe": recipe.to_dict(),
                        "history": self._task_recipe_history(recipe_id),
                    }
                )
            except (FileNotFoundError, KeyError):
                self._error("task recipe not found", 404)
            except (ValueError, json.JSONDecodeError):
                self._error("task recipe is invalid", 409)
            return
        if path == "/api/clarifications":
            self._json({"questions": self.manager.list_clarifications("pending")})
            return
        if path.startswith("/api/runs/"):
            handoff_match = re.fullmatch(
                r"/api/runs/([a-f0-9]+)/handoff\.md", path
            )
            if handoff_match:
                run_id = handoff_match.group(1)
                try:
                    run = self._run_detail(run_id)
                except KeyError:
                    self._error("未找到此运行。", 404)
                    return
                except ValueError as error:
                    self._error(str(error), 409)
                    return
                try:
                    content = render_handoff_report(
                        run,
                        artifacts_root=self.manager._run_dir(run_id) / "workspace",
                    )
                except ValueError as error:
                    self._error(str(error), 409)
                    return
                self._send_handoff_report(run_id, content)
                return
            report_match = re.fullmatch(
                r"/api/runs/([a-f0-9]+)/report\.(md|html)", path
            )
            if report_match:
                run_id, extension = report_match.groups()
                try:
                    run = self._run_detail(run_id)
                except KeyError:
                    self._error("未找到此运行。", 404)
                    return
                self._send_run_report(run, "markdown" if extension == "md" else "html")
                return
            control_match = re.fullmatch(r"/api/runs/([a-f0-9]+)/control", path)
            if control_match:
                try:
                    run = self.manager.get_run(control_match.group(1))
                except KeyError:
                    self._error("未找到此运行。", 404)
                    return
                self._json(run)
                return
            reusable_source_match = re.fullmatch(
                r"/api/runs/([a-f0-9]{16})/documents/([a-f0-9]{16})/reusable-source",
                path,
            )
            if reusable_source_match:
                try:
                    source = self.manager.reusable_source(*reusable_source_match.groups())
                except KeyError:
                    self._error("未找到此运行或文档。", 404)
                    return
                except ValueError as error:
                    self._error(str(error), 409)
                    return
                self._json({"instruction": source["instruction"], "path": source["path"]})
                return
            input_match = re.fullmatch(
                r"/api/runs/([a-f0-9]{16})/inputs/([a-f0-9]{16})/(preview|download)",
                path,
            )
            if input_match:
                run_id, attachment_id, action = input_match.groups()
                try:
                    body, filename, media_type = self.manager.attachment_content(
                        run_id, attachment_id
                    )
                except (KeyError, OSError, ValueError):
                    self._error("未找到此运行附件。", 404)
                    return
                self.send_response(200)
                response_type = "text/plain; charset=utf-8" if action == "preview" else media_type
                self.send_header("Content-Type", response_type)
                self.send_header(
                    "Content-Disposition",
                    f"{'inline' if action == 'preview' else 'attachment'}; "
                    f"filename*=UTF-8''{quote(filename, safe='')}",
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            artifact_match = re.fullmatch(
                r"/api/runs/([a-f0-9]+)/artifacts/([A-Za-z0-9_-]+)/(preview|download)",
                path,
            )
            if artifact_match:
                run_id, artifact_id, action = artifact_match.groups()
                try:
                    body, filename, media_type = ArtifactViewer(self.manager).read_artifact(
                        run_id, artifact_id
                    )
                except (ArtifactStoreError, KeyError, OSError, ValueError):
                    self._error("未找到此运行产物。", 404)
                    return
                disposition = "inline" if action == "preview" else "attachment"
                base_media_type = media_type.split(";", 1)[0].strip().lower()
                response_type = media_type
                if action == "preview" and base_media_type in {
                    "text/html",
                    "application/xhtml+xml",
                    "application/xml",
                    "text/xml",
                }:
                    response_type = "text/plain; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", response_type)
                if action == "preview" or base_media_type == "image/svg+xml":
                    self.send_header(
                        "Content-Security-Policy",
                        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox",
                    )
                if action == "preview":
                    self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header(
                    "Content-Disposition",
                    f"{disposition}; filename*=UTF-8''{quote(filename, safe='')}",
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            packet_match = re.fullmatch(r"/api/runs/([a-f0-9]+)/artifacts\.zip", path)
            if packet_match:
                try:
                    body = ArtifactViewer(self.manager).export_run(packet_match.group(1))
                except KeyError:
                    self._error("未找到此运行。", 404)
                    return
                except (ArtifactStoreError, OSError, ValueError) as error:
                    self._error(str(error), 409)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header(
                    "Content-Disposition", 'attachment; filename="omniagent-results.zip"'
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            result_match = re.fullmatch(
                r"/api/runs/([a-f0-9]+)/documents/([a-f0-9]+)/result", path
            )
            if result_match:
                run_id, document_id = result_match.groups()
                try:
                    content, filename = self.manager.result_text(run_id, document_id)
                except KeyError:
                    self._error("未找到此运行或文档。", 404)
                    return
                except ValueError as error:
                    self._error(str(error), 409)
                    return
                body = content.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/markdown; charset=utf-8")
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename*=UTF-8''" + quote(filename, safe=""),
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            zip_match = re.fullmatch(r"/api/runs/([a-f0-9]+)/results\.zip", path)
            if zip_match:
                try:
                    body = self.manager.results_zip(zip_match.group(1))
                except KeyError:
                    self._error("未找到此运行。", 404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header(
                    "Content-Disposition", 'attachment; filename="folder-task-results.zip"'
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            run_match = re.fullmatch(r"/api/runs/([a-f0-9]+)", path)
            if run_match:
                try:
                    self._json(self._run_detail(run_match.group(1)))
                except KeyError:
                    self._error("未找到此运行。", 404)
                return
        self._static(path)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/workflow-templates/import":
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) != {"template"}:
                    raise ValueError("导入模板请求必须包含 template 对象。")
                template = WorkflowTemplate.from_dict(request["template"])
                with _WORKFLOW_TEMPLATE_STORE_LOCK:
                    store = self._workflow_template_store()
                    try:
                        store.get(template.id)
                    except KeyError:
                        pass
                    else:
                        template = WorkflowTemplate(
                            id=uuid.uuid4().hex,
                            name=template.name,
                            description=template.description,
                            tags=template.tags,
                            workflow=template.workflow,
                            default_inputs=template.default_inputs,
                        )
                    saved = store.save(template)
            except (ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            except OSError as error:
                self._error(str(error), 409)
                return
            self._json({"template": saved.to_dict()}, 201)
            return
        template_workflow_match = re.fullmatch(
            r"/api/workflow-templates/([A-Za-z0-9_-]+)/workflows", path
        )
        if template_workflow_match:
            template_id = template_workflow_match.group(1)
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) - {"name"}:
                    raise ValueError("创建工作流副本的请求只能包含可选名称。")
                name = request.get("name")
                if name is not None and not isinstance(name, str):
                    raise ValueError("工作流名称必须是文本。")
                store = self._workflow_template_store()
                workflow = store.create_workflow(
                    template_id,
                    self._run_workflow_service().definitions,
                    name=name,
                )
            except KeyError:
                self._error("未找到此工作流模板。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            except OSError as error:
                self._error(str(error), 409)
                return
            self._json({"workflow": workflow.to_dict()}, 201)
            return
        if path == "/api/workflow-templates":
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) - {
                    "workflow_id", "name", "description", "tags"
                } or not {"workflow_id", "name"}.issubset(request):
                    raise ValueError("保存模板必须包含工作流 ID 和模板名称。")
                workflow_id = request["workflow_id"]
                if not isinstance(workflow_id, str):
                    raise ValueError("工作流 ID 必须是文本。")
                workflow = self._run_workflow_service().definitions.get(workflow_id)
                template = WorkflowTemplate.create(
                    workflow,
                    name=request["name"],
                    description=request.get("description", ""),
                    tags=request.get("tags", []),
                )
                with _WORKFLOW_TEMPLATE_STORE_LOCK:
                    saved = self._workflow_template_store().save(template)
            except KeyError:
                self._error("未找到此工作流。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            except OSError as error:
                self._error(str(error), 409)
                return
            self._json({"template": saved.to_dict()}, 201)
            return
        if path == "/api/run-workflows":
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) != {"workflow"}:
                    raise ValueError("新建工作流必须包含 workflow 定义。")
                definition = RunWorkflowDefinition.from_dict(request["workflow"])
                service = self._run_workflow_service()
                try:
                    service.definitions.get(definition.id)
                except KeyError:
                    pass
                else:
                    self._error("此工作流编号已存在。", 409)
                    return
                saved = service.definitions.save(definition)
            except (ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json({"workflow": saved.to_dict()}, 201)
            return
        retry_match = re.fullmatch(
            r"/api/run-replay/([a-f0-9]{32})/retry", path
        )
        if retry_match:
            try:
                request = self._body()
                if (
                    not isinstance(request, dict)
                    or set(request) != {"step_id"}
                    or not isinstance(request["step_id"], str)
                    or not request["step_id"]
                ):
                    raise ValueError("重试请求必须只包含非空文本字段 step_id。")
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            try:
                run = self._run_workflow_service().retry_step(
                    retry_match.group(1), request["step_id"]
                )
            except KeyError:
                self._error("未找到此工作流运行。", 404)
                return
            except ValueError as error:
                try:
                    self._run_workflow_service().detail(retry_match.group(1))
                except KeyError:
                    self._error("未找到此工作流运行。", 404)
                    return
                except ValueError:
                    pass
                self._error(str(error), 409)
                return
            self._json({"run": run})
            return
        human_input_match = re.fullmatch(
            r"/api/run-replay/([a-f0-9]{32})/human-input", path
        )
        if human_input_match:
            try:
                request = self._body()
                if (
                    not isinstance(request, dict)
                    or set(request) != {"text"}
                    or not isinstance(request["text"], str)
                ):
                    raise ValueError("人工输入请求必须只包含文本字段 text。")
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            try:
                run = self._run_workflow_service().submit_human_input(
                    human_input_match.group(1), request["text"]
                )
            except KeyError:
                self._error("未找到此工作流运行。", 404)
                return
            except ValueError as error:
                try:
                    self._run_workflow_service().detail(human_input_match.group(1))
                except KeyError:
                    self._error("未找到此工作流运行。", 404)
                    return
                except ValueError:
                    pass
                self._error(str(error), 409)
                return
            self._json({"run": run})
            return
        approval_match = re.fullmatch(
            r"/api/run-replay/([a-f0-9]{32})/approval", path
        )
        if approval_match:
            try:
                request = self._body()
                if (
                    not isinstance(request, dict)
                    or set(request) - {"decision", "comment"}
                    or "decision" not in request
                ):
                    raise ValueError("审核请求必须包含 decision 和可选 comment。")
                decision = request["decision"]
                comment = request.get("comment", "")
                if not isinstance(decision, str) or not isinstance(comment, str):
                    raise ValueError("审核决定和意见必须是文本。")
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            try:
                run = self._run_workflow_service().decide_approval(
                    approval_match.group(1), decision, comment
                )
            except KeyError:
                self._error("未找到此工作流运行。", 404)
                return
            except ValueError as error:
                try:
                    self._run_workflow_service().detail(approval_match.group(1))
                except KeyError:
                    self._error("未找到此工作流运行。", 404)
                    return
                except ValueError:
                    pass
                self._error(str(error), 409)
                return
            self._json({"run": run})
            return
        workflow_run_match = re.fullmatch(
            r"/api/run-workflows/([A-Za-z0-9_-]+)/runs", path
        )
        if workflow_run_match:
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) - {"values"}:
                    raise ValueError("请求只能包含工作流参数 values。")
                started = self._run_workflow_service().start(
                    workflow_run_match.group(1), request.get("values", {})
                )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(started, 202)
            return
        trigger_match = re.fullmatch(r"/webhooks/workflows/([A-Za-z0-9_-]+)", path)
        if trigger_match:
            try:
                values = self._body()
                if not isinstance(values, dict):
                    raise ValueError("工作流参数必须是 JSON 对象。")
                result = self._workflow_webhook_runner().trigger(
                    trigger_match.group(1), values
                )
            except KeyError:
                self._error("未找到此工作流触发链接。", 404)
                return
            except FileNotFoundError:
                self._error("此触发链接对应的工作流定义已不存在。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 409 if "已停用" in str(error) else 400)
                return
            self._json(result, 202)
            return
        if path == "/api/workflow-webhooks":
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) - {"workflow_id", "provider"}:
                    raise ValueError("请求必须包含工作流 ID 和可选执行服务商。")
                workflow_id = request.get("workflow_id")
                provider = request.get("provider") or None
                if not isinstance(workflow_id, str) or (
                    provider is not None and not isinstance(provider, str)
                ):
                    raise ValueError("工作流 ID 和执行服务商必须是文本。")
                webhook = self._workflow_webhook_runner().create(workflow_id, provider)
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(webhook, 201)
            return
        webhook_rotate_match = re.fullmatch(
            r"/api/workflow-webhooks/([A-Za-z0-9_-]+)/rotate", path
        )
        if webhook_rotate_match:
            try:
                request = self._body()
                if request not in ({}, None):
                    raise ValueError("轮换链接请求内容必须为空。")
                webhook = self._workflow_webhook_runner().store.rotate(
                    webhook_rotate_match.group(1)
                )
            except KeyError:
                self._error("未找到此工作流触发链接。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(webhook)
            return
        preset_copy_match = re.fullmatch(
            r"/api/workflow-input-presets/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)/copy",
            path,
        )
        if preset_copy_match:
            workflow_id, preset_id = preset_copy_match.groups()
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) - {"name"}:
                    raise ValueError("复制预设的请求只能包含可选名称。")
                name = request.get("name")
                if name is not None and not isinstance(name, str):
                    raise ValueError("预设名称必须是文本。")
                self._task_recipe_store().get(workflow_id)
                preset = self._workflow_input_preset_store().copy(
                    workflow_id, preset_id, name
                )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except ValueError as error:
                status = 404 if str(error) == "未找到此工作流输入预设。" else 400
                self._error(str(error), status)
                return
            except (TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json({"preset": preset}, 201)
            return
        preset_match = re.fullmatch(
            r"/api/workflow-input-presets/([A-Za-z0-9_-]+)", path
        )
        if preset_match:
            workflow_id = preset_match.group(1)
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) != {"name", "values"}:
                    raise ValueError("新建预设必须包含名称和输入值。")
                if not isinstance(request["values"], dict):
                    raise ValueError("预设输入必须是 JSON 对象。")
                self._task_recipe_store().get(workflow_id)
                preset = self._workflow_input_preset_store().create(
                    workflow_id, request["name"], request["values"]
                )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json({"preset": preset}, 201)
            return
        if path == "/api/folder-inbox/choose-directory":
            self._choose_folder_inbox_directory()
            return
        if path == "/api/folder-inbox/config":
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("收件箱设置必须是 JSON 对象。")
                self._json({"config": self.folder_inbox.configure(request)})
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
            except (FileNotFoundError, KeyError) as error:
                self._error(str(error) or "未找到所选工作流。", 404)
            return
        if path == "/api/folder-inbox/start":
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("开启收件箱的请求必须是 JSON 对象。")
                process_existing = request.get("process_existing", False)
                if not isinstance(process_existing, bool):
                    raise ValueError("处理已有文件选项必须是布尔值。")
                self._json(self.folder_inbox.start(process_existing=process_existing))
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
            except (FileNotFoundError, KeyError) as error:
                self._error(str(error) or "请先保存有效的收件箱设置。", 409)
            return
        if path == "/api/folder-inbox/stop":
            self._json(self.folder_inbox.stop())
            return
        control_match = re.fullmatch(r"/api/runs/([a-f0-9]+)/control", path)
        if control_match:
            run_id = control_match.group(1)
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) != {"action"}:
                    raise ValueError("请提供暂停、继续或取消操作。")
                action = request["action"]
                if not isinstance(action, str):
                    raise ValueError("运行控制操作必须是文本。")
                self.manager.control_run(run_id, action)
                self._json(self._run_detail(run_id))
            except KeyError:
                self._error("未找到此运行。", 404)
            except (ValueError, json.JSONDecodeError) as error:
                self._error(str(error), 409)
            return
        if path == "/api/folder-inbox/process-existing":
            try:
                self._json({"records": self.folder_inbox.process_existing()})
            except (ValueError, TypeError) as error:
                self._error(str(error), 409)
            return
        record_action_match = re.fullmatch(
            r"/api/folder-inbox/records/([A-Za-z0-9_-]+)/(retry|reprocess)", path
        )
        if record_action_match:
            record_id, action = record_action_match.groups()
            try:
                request = self._body()
                if request not in ({}, None):
                    raise ValueError("此操作不接受额外参数。")
                record = (
                    self.folder_inbox.retry(record_id)
                    if action == "retry"
                    else self.folder_inbox.reprocess(record_id)
                )
                self._json({"record": record})
            except KeyError:
                self._error("未找到此收件箱记录。", 404)
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 409)
            return
        delivery_match = re.fullmatch(
            r"/api/runs/([a-f0-9]+)/delivery-bundle", path
        )
        if delivery_match:
            run_id = delivery_match.group(1)
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("请求必须是 JSON 对象。")
                artifact_ids = request.get("artifact_ids")
                if not isinstance(artifact_ids, list) or not all(
                    isinstance(item, str) for item in artifact_ids
                ):
                    raise ValueError("请提供要打包的成果编号列表。")
                package_name = request.get("package_name", "任务成果包")
                note = request.get("note", "")
                if not isinstance(package_name, str) or not isinstance(note, str):
                    raise ValueError("包名和交付说明必须是文本。")
                body = create_delivery_bundle(
                    self.manager,
                    run_id,
                    artifact_ids,
                    package_name=package_name,
                    note=note,
                )
            except KeyError:
                self._error("所选成果不属于此运行或已不可用。", 404)
                return
            except (ArtifactStoreError, OSError):
                self._error("成果文件暂时不可读取，请刷新后重试。", 409)
                return
            except (ValueError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header(
                "Content-Disposition",
                f"attachment; filename*=UTF-8''{quote(bundle_filename(package_name), safe='')}",
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        form_run_match = re.fullmatch(
            r"/api/workflow-forms/([A-Za-z0-9_-]+)/runs", path
        )
        if form_run_match:
            workflow_id = form_run_match.group(1)
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) - {
                    "values", "approved", "source_run_id"
                }:
                    raise ValueError("请求必须包含表单输入和可选的审批确认。")
                values = request.get("values", {})
                approved = request.get("approved", False)
                source_run_id = request.get("source_run_id")
                if not isinstance(values, dict):
                    raise ValueError("表单输入必须是对象。")
                if not isinstance(approved, bool):
                    raise ValueError("审批确认必须是布尔值。")
                if source_run_id is not None and (
                    not isinstance(source_run_id, str) or not source_run_id
                ):
                    raise ValueError("来源运行编号必须是非空文本。")

                store = self._task_recipe_store()
                recipe = store.get(workflow_id)
                source_inputs = {}
                if source_run_id is not None:
                    try:
                        _, source_inputs = resolve_source_run(
                            store, recipe.id, source_run_id
                        )
                    except KeyError:
                        self._error("来源运行不属于此工作流或已不可用。", 404)
                        return
                form = self._workflow_form_store().get(workflow_id)
                if source_run_id is not None:
                    configured_fields = {field.variable for field in form.fields}
                    inherited_values = {
                        name: value
                        for name, value in source_inputs.items()
                        if name in configured_fields
                    }
                    inherited_values.update(
                        {
                            name: ""
                            for name in configured_fields
                            if is_sensitive_input_name(name)
                        }
                    )
                    values = {**inherited_values, **values}
                mapped = map_form_values(form, recipe.fields, values)
                recipe.render(mapped)
                trace_path = self.manager.root / "task-recipe-traces.sqlite"
                run_id = uuid.uuid4().hex
                try:
                    result = submit_recipe(
                        recipe,
                        mapped,
                        trace_path=trace_path,
                        scheduler_path=self.manager.root / "task-recipe-scheduler.sqlite",
                        artifacts_path=self.manager.root / "task-recipe-artifacts",
                        approved=approved,
                        run_id=run_id,
                    )
                except Exception:
                    failed = next(
                        (
                            event
                            for event in reversed(EventLedger(trace_path).events(run_id))
                            if event.kind == "run.failed"
                        ),
                        None,
                    )
                    if failed is None:
                        raise
                    result = {
                        "run_id": run_id,
                        "status": "failed",
                        "error": failed.payload.get("error_type", "execution_failed"),
                    }
                if result.get("status") in {"completed", "failed"}:
                    record = {**result, "inputs": mapped}
                    if source_run_id is not None:
                        record["source_run_id"] = source_run_id
                    store.record_run(recipe.id, record)
                    result["task_url"] = f"/folder-tasks?run_id={run_id}"
                    if result.get("status") == "completed":
                        result["artifact_url"] = (
                            f"/api/task-recipes/{recipe.id}/runs/{run_id}/artifact"
                        )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流或填写表单。", 404)
                return
            except PermissionError as error:
                self._error(str(error), 403)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(
                result,
                201 if result.get("status") in {"completed", "failed"} else 202,
            )
            return
        if path == "/api/table-runs/preview":
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("请求必须是 JSON 对象。")
                preview = self.table_runs.preview(
                    request.get("workflow_id"),
                    request.get("csv_text"),
                    request.get("mapping", {}),
                    request.get("id_column"),
                )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(preview)
            return
        if path == "/api/table-runs/trial":
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("请求必须是 JSON 对象。")
                result = self.table_runs.trial(
                    request.get("workflow_id"),
                    request.get("csv_text"),
                    request.get("mapping", {}),
                    request.get("row_numbers", []),
                    id_column=request.get("id_column"),
                    provider=request.get("provider", "local-text"),
                )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(result)
            return
        if path == "/api/table-runs/batches":
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("请求必须是 JSON 对象。")
                batch = self.table_runs.create(
                    request.get("workflow_id"),
                    request.get("csv_text"),
                    request.get("mapping", {}),
                    id_column=request.get("id_column"),
                    source_name=request.get("source_name", "导入的 CSV"),
                )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(batch, 201)
            return
        table_batch_action = re.fullmatch(
            r"/api/table-runs/batches/([a-f0-9]{32})/(start|retry)", path
        )
        if table_batch_action:
            batch_id, action = table_batch_action.groups()
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("请求必须是 JSON 对象。")
                if action == "start":
                    batch = self.table_runs.start(
                        batch_id, request.get("provider", "local-text")
                    )
                else:
                    batch = self.table_runs.retry(
                        batch_id,
                        request.get("row_numbers"),
                        row_updates=request.get("row_updates"),
                        provider=request.get("provider", "local-text"),
                    )
            except (FileNotFoundError, KeyError):
                self._error("未找到此表格运行。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 409)
                return
            self._json(batch, 202)
            return
        if path == "/api/workflow-schedules":
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("请求必须是 JSON 对象。")
                workflow_id = request.get("workflow_id")
                workflow = self._task_recipe_store().get(workflow_id)
                values = request.get("values", {})
                if not isinstance(values, dict):
                    raise ValueError("工作流输入必须是 JSON 对象。")
                workflow.render(values)
                schedule = self._workflow_schedule_store().create(
                    workflow_id,
                    values,
                    request.get("frequency"),
                    request.get("timezone"),
                    request.get("start_at"),
                    provider=request.get("provider"),
                    workflow_name=workflow.name,
                )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(schedule, 201)
            return
        schedule_run = re.fullmatch(
            r"/api/workflow-schedules/([A-Za-z0-9_-]+)/run", path
        )
        if schedule_run:
            try:
                request = self._body()
                if request not in ({}, None):
                    raise ValueError("立即运行不接受额外参数。")
                schedule_id = schedule_run.group(1)
                schedule = self._workflow_schedule_store().get(schedule_id)
                result = self._workflow_schedule_runner().run_now(
                    schedule_id
                )
                result["schedule_id"] = schedule_id
                result["schedule_name"] = schedule["workflow_name"]
            except (FileNotFoundError, KeyError):
                self._error("未找到此定时任务。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(result, 202)
            return
        schedule_action = re.fullmatch(
            r"/api/workflow-schedules/([A-Za-z0-9_-]+)/(pause|resume)", path
        )
        if schedule_action:
            schedule_id, action = schedule_action.groups()
            try:
                store = self._workflow_schedule_store()
                schedule = getattr(store, action)(schedule_id)
            except (FileNotFoundError, KeyError):
                self._error("未找到此定时任务。", 404)
                return
            except (ValueError, TypeError) as error:
                self._error(str(error), 409)
                return
            self._json(schedule)
            return
        if path == "/api/batch-jobs/preview":
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("请求必须是 JSON 对象")
                preview = self._batch_service().preview(
                    request.get("workflow_id"),
                    request.get("csv_text"),
                    request.get("mapping", {}),
                    request.get("id_column"),
                )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(preview)
            return
        if path == "/api/batch-jobs":
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("请求必须是 JSON 对象")
                batch = self._batch_service().create(
                    request.get("workflow_id"),
                    request.get("csv_text"),
                    request.get("mapping", {}),
                    id_column=request.get("id_column"),
                    source_name=request.get("source_name", "导入的 CSV"),
                )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(batch, 201)
            return
        batch_start_match = re.fullmatch(r"/api/batch-jobs/([a-f0-9]{32})/start", path)
        if batch_start_match:
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("请求必须是 JSON 对象")
                batch = self._batch_service().start(
                    batch_start_match.group(1), request.get("provider", "local-text")
                )
            except FileNotFoundError:
                self._error("未找到此批次。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 409)
                return
            self._json(batch, 202)
            return
        batch_stop_match = re.fullmatch(r"/api/batch-jobs/([a-f0-9]{32})/stop", path)
        if batch_stop_match:
            try:
                batch = self._batch_service().stop(batch_stop_match.group(1))
            except FileNotFoundError:
                self._error("未找到此批次。", 404)
                return
            except ValueError as error:
                self._error(str(error), 400)
                return
            self._json(batch, 202)
            return
        if path == "/api/result-comparisons":
            try:
                body = self._body()
                if not isinstance(body, dict):
                    raise ValueError("comparison request must be an object")
                left_id, right_id = body.get("left_run_id"), body.get("right_run_id")
                if not isinstance(left_id, str) or not isinstance(right_id, str):
                    raise ValueError("left_run_id and right_run_id are required")
                store = self._comparison_store()
                comparison = store.create(left_id, right_id)
                if "notes" in body or "preferred_run_id" in body:
                    comparison = store.update(
                        comparison["id"],
                        notes=body.get("notes"),
                        preferred_run_id=body.get("preferred_run_id"),
                    )
            except KeyError:
                self._error("completed run not found", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(comparison, 201)
            return
        if path == "/api/task-recipes/preview":
            try:
                request = self._body()
                if not isinstance(request, dict) or not isinstance(request.get("definition"), dict):
                    raise ValueError("definition must be a recipe object")
                values = request.get("values", {})
                if not isinstance(values, dict):
                    raise ValueError("values must be an object")
                recipe = TaskRecipe.from_dict(request["definition"])
                self._json({"request": recipe.render(values)})
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
            return
        if path == "/api/task-recipes/from-run":
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("request must be a JSON object")
                if request.get("use_instructions") is not True:
                    raise ValueError("select the successful task instructions to save a recipe")
                name = request.get("name")
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("recipe name is required")
                run_id = request.get("run_id")
                document_id = request.get("document_id")
                if not isinstance(run_id, str) or not isinstance(document_id, str):
                    raise ValueError("a successful task document must be selected")
                variable_fields = request.get("variable_fields", [])
                if not isinstance(variable_fields, list):
                    raise ValueError("variable_fields must be an array")
                for row in variable_fields:
                    if not isinstance(row, dict):
                        raise ValueError("each variable field must be an object")
                    if not isinstance(row.get("name"), str) or not isinstance(
                        row.get("source"), str
                    ):
                        raise ValueError("each variable field needs a name and selected source")
                attachment_fields = request.get("attachment_fields", [])
                if not isinstance(attachment_fields, list):
                    raise ValueError("attachment_fields must be an array")
                for row in attachment_fields:
                    if not isinstance(row, dict):
                        raise ValueError("each attachment field must be an object")
                description = request.get("description", "")
                recipe = create_recipe_from_run(
                    self.manager,
                    self._task_recipe_store(),
                    run_id=run_id,
                    document_id=document_id,
                    name=name.strip(),
                    description=description,
                    variable_fields=variable_fields,
                    attachment_fields=attachment_fields,
                )
            except KeyError:
                self._error("successful task document not found", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json({"recipe": recipe.to_dict(), "history": []}, 201)
            return
        recipe_run_match = re.fullmatch(r"/api/task-recipes/([A-Za-z0-9_-]+)/runs", path)
        if recipe_run_match:
            recipe_id = recipe_run_match.group(1)
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("request must be a JSON object")
                values = request.get("values", {})
                approved = request.get("approved", False)
                if not isinstance(values, dict):
                    raise ValueError("values must be an object")
                if not isinstance(approved, bool):
                    raise ValueError("approved must be a boolean")
                store = self._task_recipe_store()
                recipe = store.get(recipe_id)
                result = submit_recipe(
                    recipe,
                    values,
                    trace_path=self.manager.root / "task-recipe-traces.sqlite",
                    scheduler_path=self.manager.root / "task-recipe-scheduler.sqlite",
                    artifacts_path=self.manager.root / "task-recipe-artifacts",
                    approved=approved,
                )
                if result.get("status") == "completed":
                    store.record_run(recipe.id, {**result, "inputs": values})
                    result["artifact_url"] = (
                        f"/api/task-recipes/{recipe.id}/runs/{result['run_id']}/artifact"
                    )
            except FileNotFoundError:
                self._error("task recipe not found", 404)
                return
            except KeyError:
                self._error("task recipe not found", 404)
                return
            except PermissionError as error:
                self._error(str(error), 403)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(result, 201 if result.get("status") == "completed" else 202)
            return
        answer_match = re.fullmatch(r"/api/clarifications/([A-Za-z0-9_-]+)/answer", path)
        if answer_match:
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("request must be a JSON object")
                question = self.manager.answer_clarification(
                    answer_match.group(1), request.get("answer")
                )
                run = self.manager.get_run(question["run_id"])
            except KeyError:
                self._error("clarification question or task not found", 404)
                return
            except (ValueError, json.JSONDecodeError) as error:
                self._error(str(error), 409)
                return
            self._json({"question": question, "run": run}, 202)
            return
        if path == "/api/runs":
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("request must be a JSON object")
                run = self.manager.start_run(
                    request.get("instruction"),
                    request.get("documents"),
                    attachments=request.get("attachments"),
                    execution=request.get("execution", "agent"),
                    declared_artifacts=request.get("declared_artifacts"),
                )
                run = self._run_detail(run["run_id"])
            except (ValueError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(run, 201)
            return
        if path.startswith("/api/runs/") and path.endswith("/artifacts.zip"):
            zip_match = re.fullmatch(r"/api/runs/([a-f0-9]+)/artifacts\.zip", path)
            if not zip_match:
                self._error("run not found", 404)
                return
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("request must be a JSON object")
                artifact_ids = request.get("artifact_ids")
                if not isinstance(artifact_ids, list) or not all(
                    isinstance(item, str) for item in artifact_ids
                ):
                    raise ValueError("artifact_ids must be a list of artifact IDs")
                body = self.manager.artifacts_zip(zip_match.group(1), artifact_ids)
            except KeyError:
                self._error("run artifact not found", 404)
                return
            except (ValueError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header(
                "Content-Disposition", 'attachment; filename="file-task-outputs.zip"'
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        retry_match = re.fullmatch(
            r"/api/runs/([a-f0-9]+)/documents/([a-f0-9]+)/retry", path
        )
        if retry_match:
            run_id, document_id = retry_match.groups()
            try:
                run = self.manager.retry_document(run_id, document_id)
            except KeyError:
                self._error("run or document not found", 404)
                return
            except ValueError as error:
                self._error(str(error), 409)
                return
            self._json(run, 202)
            return
        approval_match = re.fullmatch(
            r"/api/runs/([a-f0-9]+)/documents/([a-f0-9]+)/approval", path
        )
        if approval_match:
            run_id, document_id = approval_match.groups()
            try:
                request = self._body()
                if not isinstance(request, dict):
                    raise ValueError("request must be a JSON object")
                run = self.manager.decide_approval(
                    run_id, document_id, request.get("decision")
                )
            except KeyError:
                self._error("run or document not found", 404)
                return
            except (ValueError, json.JSONDecodeError) as error:
                self._error(str(error), 409)
                return
            self._json(run, 202)
            return
        self._error("未找到请求的接口。", 404)

    def do_PATCH(self) -> None:
        path = urlsplit(self.path).path
        workflow_favorite_match = re.fullmatch(
            r"/api/run-replay/([a-f0-9]{32})/favorite", path
        )
        if workflow_favorite_match:
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) != {"favorite"}:
                    raise ValueError("请求必须只包含 favorite 布尔值。")
                if not isinstance(request["favorite"], bool):
                    raise ValueError("favorite must be a boolean")
                run = self._run_workflow_service().set_favorite(
                    workflow_favorite_match.group(1), request["favorite"]
                )
            except KeyError:
                self._error("未找到此工作流运行。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json({"run": run})
            return
        favorite_match = re.fullmatch(r"/api/runs/([a-f0-9]+)/favorite", path)
        if favorite_match:
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) != {"favorite"}:
                    raise ValueError("请求必须只包含 favorite 布尔值。")
                if not isinstance(request["favorite"], bool):
                    raise ValueError("favorite must be a boolean")
                run = self.manager.set_run_favorite(
                    favorite_match.group(1), request["favorite"]
                )
                # Return the same fully expanded shape as GET /api/runs/{id}.
                # The manager result already contains document and artifact
                # metadata, while _run_detail also fills gallery URLs for
                # artifacts declared by a workflow.
                run = self._run_detail(favorite_match.group(1))
            except KeyError:
                self._error("未找到此运行。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(run)
            return
        webhook_match = re.fullmatch(r"/api/workflow-webhooks/([A-Za-z0-9_-]+)", path)
        if webhook_match:
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) != {"enabled"}:
                    raise ValueError("请求必须只包含 enabled 布尔值。")
                webhook = self._workflow_webhook_runner().store.update(
                    webhook_match.group(1), enabled=request["enabled"]
                )
            except KeyError:
                self._error("未找到此工作流触发链接。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(webhook)
            return
        schedule_match = re.fullmatch(r"/api/workflow-schedules/([A-Za-z0-9_-]+)", path)
        if schedule_match:
            try:
                changes = self._body()
                if not isinstance(changes, dict):
                    raise ValueError("请求必须是 JSON 对象。")
                if set(changes) - {"values", "frequency", "timezone", "start_at", "provider"}:
                    raise ValueError("只能修改输入、频率、时区、下次运行时间和执行服务商。")
                store = self._workflow_schedule_store()
                if "values" in changes:
                    current = store.get(schedule_match.group(1))
                    workflow = self._task_recipe_store().get(current["workflow_id"])
                    if not isinstance(changes["values"], dict):
                        raise ValueError("工作流输入必须是 JSON 对象。")
                    workflow.render(changes["values"])
                schedule = store.update(schedule_match.group(1), **changes)
            except (FileNotFoundError, KeyError):
                self._error("未找到此定时任务。", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(schedule)
            return
        comparison_match = re.fullmatch(r"/api/result-comparisons/([a-f0-9]+)", path)
        if comparison_match:
            try:
                body = self._body()
                if not isinstance(body, dict) or set(body) - {"notes", "preferred_run_id"}:
                    raise ValueError("only notes and preferred_run_id can be updated")
                comparison = self._comparison_store().update(
                    comparison_match.group(1), **body
                )
            except KeyError:
                self._error("comparison not found", 404)
                return
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(comparison)
            return
        recipe_match = re.fullmatch(r"/api/task-recipes/([A-Za-z0-9_-]+)", path)
        if recipe_match:
            recipe_id = recipe_match.group(1)
            try:
                definition = self._body()
                if not isinstance(definition, dict):
                    raise ValueError("task recipe definition must be an object")
                recipe = TaskRecipe.from_dict(definition)
                if recipe.id != recipe_id:
                    raise ValueError("task recipe id cannot be changed")
                store = self._task_recipe_store()
                store.get(recipe_id)
                store.save(recipe)
            except (FileNotFoundError, KeyError):
                self._error("task recipe not found", 404)
                return
            except (ValueError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json(
                {
                    "recipe": recipe.to_dict(),
                    "history": self._task_recipe_history(recipe_id),
                }
            )
            return
        app_match = re.fullmatch(r"/api/task-apps/([A-Za-z0-9_-]+)", path)
        if not app_match:
            self._error("not found", 404)
            return
        app_id = app_match.group(1)
        try:
            definition = self._body()
            if not isinstance(definition, dict):
                raise ValueError("task app definition must be an object")
            app = TaskApp.from_dict(definition)
            if app.id != app_id:
                raise ValueError("task app id cannot be changed")
            store = self._task_app_store()
            store.get(app_id)
            store.save(app)
        except (FileNotFoundError, KeyError):
            self._error("task app not found", 404)
            return
        except (ValueError, json.JSONDecodeError) as error:
            self._error(str(error), 400)
            return
        self._json({"app": app.to_dict(), "history": self._task_app_history(app_id)})

    def do_DELETE(self) -> None:
        path = urlsplit(self.path).path
        webhook_match = re.fullmatch(r"/api/workflow-webhooks/([A-Za-z0-9_-]+)", path)
        if webhook_match:
            try:
                self._workflow_webhook_runner().store.delete(webhook_match.group(1))
            except KeyError:
                self._error("未找到此工作流触发链接。", 404)
                return
            self._json({"deleted": True})
            return
        preset_match = re.fullmatch(
            r"/api/workflow-input-presets/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)",
            path,
        )
        if preset_match:
            workflow_id, preset_id = preset_match.groups()
            try:
                self._task_recipe_store().get(workflow_id)
                self._workflow_input_preset_store().delete(workflow_id, preset_id)
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except ValueError as error:
                status = 404 if str(error) == "未找到此工作流输入预设。" else 400
                self._error(str(error), status)
                return
            self._json({"deleted": True})
            return
        schedule_match = re.fullmatch(r"/api/workflow-schedules/([A-Za-z0-9_-]+)", path)
        if not schedule_match:
            self._error("未找到请求的接口。", 404)
            return
        try:
            self._workflow_schedule_store().delete(schedule_match.group(1))
        except (FileNotFoundError, KeyError):
            self._error("未找到此定时任务。", 404)
            return
        except ValueError as error:
            self._error(str(error), 409)
            return
        self._json({"deleted": True})

    def do_PUT(self) -> None:
        path = urlsplit(self.path).path
        workflow_match = re.fullmatch(r"/api/run-workflows/([A-Za-z0-9_-]+)", path)
        if workflow_match:
            workflow_id = workflow_match.group(1)
            store = self._run_workflow_service().definitions
            try:
                store.get(workflow_id)
            except KeyError:
                self._error("未找到此工作流。", 404)
                return
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) != {"workflow"}:
                    raise ValueError("更新工作流必须包含 workflow 定义。")
                definition = RunWorkflowDefinition.from_dict(request["workflow"])
                if definition.id != workflow_id:
                    raise ValueError("工作流编号不能与请求路径不一致。")
                saved = store.save(definition)
            except (ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json({"workflow": saved.to_dict()})
            return
        preset_match = re.fullmatch(
            r"/api/workflow-input-presets/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)",
            path,
        )
        if preset_match:
            workflow_id, preset_id = preset_match.groups()
            try:
                request = self._body()
                if not isinstance(request, dict) or set(request) != {"name", "values"}:
                    raise ValueError("更新预设必须包含名称和输入值。")
                if not isinstance(request["values"], dict):
                    raise ValueError("预设输入必须是 JSON 对象。")
                self._task_recipe_store().get(workflow_id)
                preset = self._workflow_input_preset_store().update(
                    workflow_id, preset_id, request["name"], request["values"]
                )
            except (FileNotFoundError, KeyError):
                self._error("未找到此工作流。", 404)
                return
            except ValueError as error:
                status = 404 if str(error) == "未找到此工作流输入预设。" else 400
                self._error(str(error), status)
                return
            except (TypeError, json.JSONDecodeError) as error:
                self._error(str(error), 400)
                return
            self._json({"preset": preset})
            return
        form_match = re.fullmatch(r"/api/workflow-forms/([A-Za-z0-9_-]+)", path)
        if not form_match:
            self._error("未找到请求的接口。", 404)
            return
        workflow_id = form_match.group(1)
        try:
            request = self._body()
            if not isinstance(request, dict) or set(request) != {"fields"}:
                raise ValueError("表单配置必须只包含字段列表。")
            store = self._task_recipe_store()
            recipe = store.get(workflow_id)
            form = WorkflowForm.create(workflow_id, request["fields"])
            self._workflow_form_store().save(form, recipe.fields)
        except (FileNotFoundError, KeyError):
            self._error("未找到此工作流。", 404)
            return
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            self._error(str(error), 400)
            return
        self._json({"form": form.to_dict()})

    def log_message(self, format: str, *args: object) -> None:
        super().log_message(format, *args)


def serve(
    host: str = "127.0.0.1", port: int = 8765, data_dir: str | Path = ".folder_tasks",
    *, policy: Policy | None = None, landing_path: str = "folder-tasks",
) -> None:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("the folder-task web app can only bind to a loopback address")
    manager = FolderTaskManager(data_dir, policy=policy)
    folder_inbox = FolderInboxService(manager.root)
    folder_inbox.resume()
    from ..workflow_schedules import WorkflowScheduleRunner

    schedule_runner = WorkflowScheduleRunner(manager.root)
    run_workflow_service = RunWorkflowService(manager.root)
    try:
        schedule_runner.start()
        handler = type(
            "ConfiguredFolderTaskHandler",
            (FolderTaskHandler,),
            {
                "manager": manager,
                "batch_jobs": BatchJobService(manager.root),
                "run_workflow_service": run_workflow_service,
                "table_runs": BatchWorkflowRunService(
                    manager.root,
                    workflow_service=run_workflow_service,
                ),
                "folder_inbox": folder_inbox,
                "workflow_schedule_runner": schedule_runner,
                "workflow_webhook_runner": WorkflowWebhookRunner(manager.root),
            },
        )
        server = ThreadingHTTPServer((host, port), handler)
        print(f"文件任务和定时工作流已启动：http://{host}:{server.server_port}/{landing_path}")
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if "server" in locals():
            server.server_close()
        schedule_runner.stop()
        folder_inbox.close()
