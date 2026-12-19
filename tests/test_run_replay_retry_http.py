from __future__ import annotations

import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_replay.runner import create_run
from omniagent.run_to_workflow.service import RunWorkflowService


def test_retry_http_returns_updated_run_and_maps_missing_or_invalid_runs():
    run_id = "a" * 32
    updated_run = {
        "run_id": run_id,
        "status": "succeeded",
        "steps": [{"step_id": "generate", "status": "succeeded", "output": "Recovered"}],
        "retries": [{"step_id": "generate", "kind": "retry", "status": "succeeded"}],
    }

    class RetryService:
        def __init__(self):
            self.calls = []

        def retry_step(self, requested_run_id, step_id):
            self.calls.append((requested_run_id, step_id))
            if requested_run_id != run_id:
                raise KeyError(requested_run_id)
            if step_id != "generate":
                raise ValueError("该步骤当前不可重试。")
            return updated_run

        def detail(self, requested_run_id):
            if requested_run_id != run_id:
                raise KeyError(requested_run_id)
            return {"run_id": run_id, "status": "failed"}

    service = RetryService()
    handler = type(
        "RetryHandler",
        (FolderTaskHandler,),
        {"run_workflow_service": service},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}/api/run-replay"

    def post(requested_run_id: str, body: dict) -> tuple[int, dict]:
        request = Request(
            f"{endpoint}/{requested_run_id}/retry",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    try:
        status, payload = post(run_id, {"step_id": "generate"})
        assert status == 200
        assert payload == {"run": updated_run}
        assert service.calls == [(run_id, "generate")]

        status, payload = post("f" * 32, {"step_id": "generate"})
        assert status == 404
        assert payload == {"error": "未找到此工作流运行。"}

        status, payload = post(run_id, {"step_id": "missing"})
        assert status == 409
        assert payload == {"error": "该步骤当前不可重试。"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_retry_failed_run_http_retries_real_failed_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    service = RunWorkflowService(tmp_path)
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "http-retry-failed-run",
                "tasks": [
                    {
                        "id": "publish",
                        "payload": {
                            "operation": "write_file",
                            "filename": "report.txt",
                            "input": "Recovered report",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    blocker = service.output_directory
    blocker.write_text("temporarily blocks workflow output", encoding="utf-8")
    source = create_run(workflow, runs=service.runs, artifacts=service.artifacts)
    source_path = service.runs / f"{source['run_id']}.json"
    source_bytes = source_path.read_bytes()
    assert source["status"] == "failed"

    blocker.unlink()
    handler = type(
        "RetryFailedHandler",
        (FolderTaskHandler,),
        {"run_workflow_service": service},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    request = Request(
        f"http://127.0.0.1:{server.server_port}/api/run-replay/"
        f"{source['run_id']}/retry-failed",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=5) as response:
            status = response.status
            payload = json.loads(response.read())
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

    assert status == 200
    retried = payload["run"]
    assert retried["kind"] == "retry"
    assert retried["run_id"] != source["run_id"]
    assert retried["source_run_id"] == source["run_id"]
    assert retried["status"] == "succeeded"
    assert source_path.read_bytes() == source_bytes
    assert service.detail(source["run_id"])["status"] == "failed"
    details = service.detail(retried["run_id"])
    assert details["steps"][0]["status"] == "succeeded"
    assert (
        tmp_path
        / "workflow-output"
        / retried["run_id"]
        / "report.txt"
    ).read_text(encoding="utf-8") == "Recovered report"
