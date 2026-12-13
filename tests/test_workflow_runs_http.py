from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler


class StubRunWorkflowService:
    def __init__(self) -> None:
        self.runs: list[dict[str, object]] = []
        self.run_detail: dict[str, object] = {}
        self.resume_result: dict[str, object] = {}
        self.resume_error: Exception | None = None
        self.detail_error: Exception | None = None
        self.resume_calls: list[tuple[str, str, object]] = []

    def list_runs(self) -> list[dict[str, object]]:
        return self.runs

    def detail(self, run_id: str) -> dict[str, object]:
        if self.detail_error is not None:
            raise self.detail_error
        return self.run_detail

    def resume_step(
        self, run_id: str, step_id: str, *, input_override: object = None
    ) -> dict[str, object]:
        self.resume_calls.append((run_id, step_id, input_override))
        if self.resume_error is not None:
            raise self.resume_error
        return self.resume_result


@contextmanager
def _serve(tmp_path, service: StubRunWorkflowService) -> Iterator[str]:
    manager = FolderTaskManager(tmp_path / "workspace")
    handler = type(
        "WorkflowRunsHandler",
        (FolderTaskHandler,),
        {"manager": manager, "run_workflow_service": service},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _json_request(url: str, method: str = "GET", body: object | bytes | None = None):
    data = body if isinstance(body, bytes) else (
        json.dumps(body).encode("utf-8") if body is not None else None
    )
    request = Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method=method,
    )
    with urlopen(request, timeout=5) as response:
        payload = json.loads(response.read())
        return response.status, payload


def _http_error_code(url: str, method: str = "GET", body: object | bytes | None = None) -> int:
    data = body if isinstance(body, bytes) else (
        json.dumps(body).encode("utf-8") if body is not None else None
    )
    request = Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method=method,
    )
    try:
        urlopen(request, timeout=5)
    except HTTPError as error:
        return error.code
    raise AssertionError("request should have returned an HTTP error")


def test_run_history_filters_by_status_and_rejects_invalid_queries(tmp_path):
    service = StubRunWorkflowService()
    service.runs = [
        {"run_id": "running", "status": "running"},
        {"run_id": "failed", "status": "failed"},
    ]

    with _serve(tmp_path, service) as base_url:
        status, response = _json_request(
            f"{base_url}/api/run-workflows/runs?status=failed"
        )
        assert status == 200
        assert response == {"runs": [{"run_id": "failed", "status": "failed"}]}

        for query in ("status=", "status=failed&status=running", "other=failed"):
            assert _http_error_code(
                f"{base_url}/api/run-workflows/runs?{query}"
            ) == 400


def test_run_detail_preserves_failed_step_error(tmp_path):
    run_id = "a" * 32
    service = StubRunWorkflowService()
    service.run_detail = {
        "run_id": run_id,
        "status": "failed",
        "steps": [
            {"step_id": "broken", "status": "failed", "error": "worker crashed"}
        ],
    }

    with _serve(tmp_path, service) as base_url:
        status, response = _json_request(f"{base_url}/api/run-replay/{run_id}")

    assert status == 200
    assert response["steps"][0]["error"] == "worker crashed"


def test_resume_forwards_step_and_input_override(tmp_path):
    run_id = "b" * 32
    service = StubRunWorkflowService()
    service.resume_result = {"run_id": run_id, "status": "succeeded"}
    input_override = {"replacement": "corrected value"}

    with _serve(tmp_path, service) as base_url:
        status, response = _json_request(
            f"{base_url}/api/run-replay/{run_id}/resume",
            method="POST",
            body={"step_id": "transform", "input_override": input_override},
        )

    assert status == 200
    assert response == {"run": service.resume_result}
    assert service.resume_calls == [(run_id, "transform", input_override)]


def test_resume_rejects_malformed_requests(tmp_path):
    run_id = "c" * 32
    service = StubRunWorkflowService()
    requests = (
        b"{",
        {},
        {"step_id": "  "},
        {"step_id": "step", "unexpected": True},
        {"step_id": 3},
    )

    with _serve(tmp_path, service) as base_url:
        endpoint = f"{base_url}/api/run-replay/{run_id}/resume"
        for body in requests:
            assert _http_error_code(endpoint, method="POST", body=body) == 400

    assert service.resume_calls == []


def test_resume_maps_missing_and_invalid_run_states(tmp_path):
    run_id = "d" * 32
    service = StubRunWorkflowService()
    service.resume_error = KeyError(run_id)

    with _serve(tmp_path, service) as base_url:
        endpoint = f"{base_url}/api/run-replay/{run_id}/resume"
        assert _http_error_code(
            endpoint, method="POST", body={"step_id": "retry"}
        ) == 404

        service.resume_error = ValueError("run is not resumable")
        service.detail_error = None
        assert _http_error_code(
            endpoint, method="POST", body={"step_id": "retry"}
        ) == 409

        service.detail_error = KeyError(run_id)
        assert _http_error_code(
            endpoint, method="POST", body={"step_id": "retry"}
        ) == 404
