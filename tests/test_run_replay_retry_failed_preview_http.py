from __future__ import annotations

import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_replay.runner import create_run
from omniagent.run_to_workflow.service import RunWorkflowService


def test_retry_failed_preview_http_returns_plan_and_maps_errors(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    service = RunWorkflowService(tmp_path)
    failed_workflow = tmp_path / "failed-workflow.json"
    failed_workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "http-retry-failed-preview",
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
    failed_run = create_run(
        failed_workflow, runs=service.runs, artifacts=service.artifacts
    )
    source_path = service.runs / f"{failed_run['run_id']}.json"
    source_bytes = source_path.read_bytes()
    assert failed_run["status"] == "failed"

    blocker.unlink()
    successful_workflow = tmp_path / "successful-workflow.json"
    successful_workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "http-retry-failed-preview-successful",
                "tasks": [
                    {
                        "id": "prepare",
                        "payload": {"operation": "copy", "input": "Source text"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    successful_run = create_run(
        successful_workflow, runs=service.runs, artifacts=service.artifacts
    )
    invalid_run_id = "e" * 32
    (service.runs / f"{invalid_run_id}.json").write_text("{invalid", encoding="utf-8")

    handler = type(
        "RetryFailedPreviewHandler",
        (FolderTaskHandler,),
        {"run_workflow_service": service},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}/api/run-replay"

    def get(requested_run_id: str) -> tuple[int, dict]:
        request = Request(f"{endpoint}/{requested_run_id}/retry-failed-preview")
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    try:
        status, payload = get(failed_run["run_id"])
        assert status == 200
        preview = payload["preview"]
        assert preview["run_id"] == failed_run["run_id"]
        assert preview["workflow_id"] == "http-retry-failed-preview"
        assert preview["status"] == preview["source_status"] == "failed"
        assert preview["failed_steps"][0]["step_id"] == "publish"
        assert preview["failed_steps"][0]["reason"]
        assert preview["pending_steps"] == ["publish"]
        assert preview["execute_steps"] == ["publish"]
        assert preview["reuse_steps"] == []
        assert source_path.read_bytes() == source_bytes

        status, payload = get("f" * 32)
        assert status == 404
        assert payload == {"error": "未找到此工作流运行。"}

        status, payload = get(invalid_run_id)
        assert status == 409
        assert payload["error"]

        status, payload = get(successful_run["run_id"])
        assert status == 409
        assert payload == {"error": "run has no failed, timed out, or cancelled steps to resume"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
