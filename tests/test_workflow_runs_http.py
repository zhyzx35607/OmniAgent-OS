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
from omniagent.run_to_workflow import RunWorkflowDefinition, create_run_from_workflow
from omniagent.run_to_workflow.service import RunWorkflowService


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
def _serve(tmp_path, service: StubRunWorkflowService | RunWorkflowService) -> Iterator[str]:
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


def _run_file_workflow(service: RunWorkflowService, workflow_id: str) -> str:
    definition = RunWorkflowDefinition.from_dict({
        "schema_version": 1,
        "id": workflow_id,
        "name": workflow_id,
        "source_run_id": "source",
        "input_fields": [
            {
                "task_id": "prepare",
                "name": "source",
                "label": "Source",
                "kind": "text",
                "required": True,
            }
        ],
        "tasks": [
            {"id": "prepare", "payload": {"operation": "copy"}},
            {
                "id": "write",
                "depends_on": ["prepare"],
                "payload": {"operation": "write_file", "filename": "note.txt"},
            },
            {
                "id": "finish",
                "depends_on": ["write"],
                "payload": {"operation": "append", "suffix": "!"},
            },
        ],
    })
    run = create_run_from_workflow(
        definition,
        runs=service.runs,
        artifacts=service.artifacts,
        values={"prepare": "original"},
        output_directory=service.output_directory,
    )
    return run["run_id"]


def test_resume_only_failed_step_and_persist_downstream_results(tmp_path):
    service = RunWorkflowService(tmp_path / "workspace")
    service.output_directory.touch()
    failed_id = _run_file_workflow(service, "notes")
    service.output_directory.unlink()

    with _serve(tmp_path, service) as base_url:
        detail_url = f"{base_url}/api/run-replay/{failed_id}"
        _, failed = _json_request(detail_url)
        assert failed["status"] == "failed"
        assert [step["status"] for step in failed["steps"]] == [
            "succeeded", "failed", "skipped"
        ]
        assert failed["steps"][1]["error"]
        for step_id in ("prepare", "finish"):
            assert _http_error_code(
                f"{detail_url}/resume", "POST", {"step_id": step_id}
            ) == 409

        status, response = _json_request(
            f"{detail_url}/resume",
            "POST",
            {"step_id": "write", "input_override": "corrected"},
        )

    assert status == 200
    resumed = response["run"]
    resumed_id = resumed["run_id"]
    assert resumed_id != failed_id
    assert resumed["source_run_id"] == failed_id
    assert resumed["status"] == "succeeded"
    assert resumed["reused_steps"] == ["prepare"]
    assert resumed["executed_steps"] == ["write", "finish"]
    assert failed["steps"][0]["output_artifact"]
    assert resumed["steps"][0]["output_artifact"] == failed["steps"][0]["output_artifact"]
    saved_service = RunWorkflowService(service.root)
    saved_failed = saved_service.detail(failed_id)
    assert saved_failed["status"] == "failed"
    assert saved_failed["steps"] == failed["steps"]
    saved_resumed = saved_service.detail(resumed_id)
    assert saved_resumed["status"] == "succeeded"
    assert saved_resumed["steps"] == resumed["steps"]
    assert saved_resumed["steps"][1]["error"] is None
    assert (
        saved_resumed["steps"][2]["input"]["dependencies"]["write"]["content"]
        == "corrected"
    )
    note = service.output_directory / resumed_id / "note.txt"
    assert note.read_text(encoding="utf-8") == "corrected"


def test_run_history_filters_saved_runs_by_workflow_and_status(tmp_path):
    service = RunWorkflowService(tmp_path / "workspace")
    service.output_directory.touch()
    failed_id = _run_file_workflow(service, "alpha")
    _run_file_workflow(service, "beta")
    service.output_directory.unlink()
    succeeded_id = _run_file_workflow(service, "alpha")

    with _serve(tmp_path, service) as base_url:
        endpoint = f"{base_url}/api/run-workflows/runs?workflow_id=alpha"
        _, history = _json_request(endpoint)
        assert {run["run_id"] for run in history["runs"]} == {failed_id, succeeded_id}
        assert {run["workflow_id"] for run in history["runs"]} == {"alpha"}
        succeeded = next(run for run in history["runs"] if run["run_id"] == succeeded_id)
        assert isinstance(succeeded["started_at"], str) and succeeded["started_at"]
        assert isinstance(succeeded["input_summary"], str)
        assert "original" in succeeded["input_summary"]
        assert isinstance(succeeded["output_summary"], str)
        assert "original" in succeeded["output_summary"]
        _, filtered = _json_request(f"{endpoint}&status=failed")
        assert [run["run_id"] for run in filtered["runs"]] == [failed_id]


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
