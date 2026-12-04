"""Local HTTP application for the folder-task page and run API."""

from __future__ import annotations

import json
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

from ..artifact_store import ArtifactStoreError
from ..policy import Policy
from ..submission import open_artifact
from ..task_apps import TaskApp, TaskAppStore
from .manager import FolderTaskManager

WEB_ROOT = Path(__file__).with_name("web")
MAX_REQUEST_BYTES = 36 * 1024 * 1024


class FolderTaskHandler(BaseHTTPRequestHandler):
    manager: FolderTaskManager

    def _json(self, value: object, status: int = 200) -> None:
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, message: str, status: int) -> None:
        self._json({"error": message}, status)

    def _body(self) -> object:
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("invalid content length") from error
        if content_length < 0 or content_length > MAX_REQUEST_BYTES:
            raise ValueError("request body exceeds 36 MiB")
        return json.loads(self.rfile.read(content_length))

    def _task_app_store(self) -> TaskAppStore:
        return TaskAppStore(self.manager.root / "task-apps")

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
        if path in {"/", "/home"}:
            file_path = WEB_ROOT / "home.html"
        elif path in {"/folder-tasks", "/folder-tasks/"}:
            file_path = WEB_ROOT / "index.html"
        elif path.startswith("/folder-tasks/assets/"):
            name = path.removeprefix("/folder-tasks/assets/")
            if name not in {"app.js", "clarifications.js", "inbox.js", "styles.css"}:
                self._error("not found", 404)
                return
            file_path = WEB_ROOT / name
        else:
            self._error("not found", 404)
            return
        try:
            body = file_path.read_bytes()
        except OSError:
            self._error("folder-task web assets are unavailable", 404)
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
        path = urlsplit(self.path).path
        if path == "/api/clarifications":
            self._json({"questions": self.manager.list_clarifications("pending")})
            return
        if path.startswith("/api/runs/"):
            artifact_match = re.fullmatch(
                r"/api/runs/([a-f0-9]+)/artifacts/([A-Za-z0-9_-]+)/(preview|download)",
                path,
            )
            if artifact_match:
                run_id, artifact_id, action = artifact_match.groups()
                try:
                    body, filename, media_type = self.manager.artifact_content(
                        run_id, artifact_id
                    )
                except KeyError:
                    self._error("run artifact not found", 404)
                    return
                disposition = "inline" if action == "preview" else "attachment"
                self.send_response(200)
                self.send_header("Content-Type", media_type)
                self.send_header(
                    "Content-Disposition",
                    f"{disposition}; filename*=UTF-8''{quote(filename, safe='')}",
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
                    self._error("run or document not found", 404)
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
                    self._error("run not found", 404)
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
                    self._json(self.manager.get_run(run_match.group(1)))
                except KeyError:
                    self._error("run not found", 404)
                return
        self._static(path)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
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
                )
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
        self._error("not found", 404)

    def do_PATCH(self) -> None:
        path = urlsplit(self.path).path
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

    def log_message(self, format: str, *args: object) -> None:
        super().log_message(format, *args)


def serve(
    host: str = "127.0.0.1", port: int = 8765, data_dir: str | Path = ".folder_tasks",
    *, policy: Policy | None = None,
) -> None:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("the folder-task web app can only bind to a loopback address")
    handler = type(
        "ConfiguredFolderTaskHandler",
        (FolderTaskHandler,),
        {"manager": FolderTaskManager(data_dir, policy=policy)},
    )
    server = ThreadingHTTPServer((host, port), handler)
    print(f"Folder tasks available at http://{host}:{server.server_port}/folder-tasks")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
