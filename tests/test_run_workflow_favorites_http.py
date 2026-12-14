import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_replay.runner import create_run
from omniagent.run_to_workflow.service import RunWorkflowService


@pytest.fixture
def workflow_api(tmp_path):
    manager = FolderTaskManager(tmp_path / "workspace")
    service = RunWorkflowService(manager.root)
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(
        json.dumps({
            "schema_version": 1,
            "id": "http-favorite-test",
            "tasks": [{
                "id": "copy",
                "payload": {"operation": "copy", "input": "done"},
            }],
        }),
        encoding="utf-8",
    )
    run = create_run(
        workflow_path,
        runs=service.runs,
        artifacts=service.artifacts,
    )
    handler = type(
        "WorkflowFavoriteHandler",
        (FolderTaskHandler,),
        {"manager": manager, "run_workflow_service": service},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", run["run_id"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _request(base_url, path, method="GET", body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = Request(
        base_url + path,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method=method,
    )
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except HTTPError as error:
        return error.code, json.loads(error.read())


def test_workflow_runs_api_filters_favorites_and_patches_run(workflow_api):
    base_url, run_id = workflow_api

    status, all_runs = _request(base_url, "/api/run-workflows/runs")
    assert status == 200
    assert [run["run_id"] for run in all_runs["runs"]] == [run_id]
    assert all_runs["runs"][0]["favorite"] is False

    status, favorites = _request(base_url, "/api/run-workflows/runs?favorite=true")
    assert status == 200
    assert favorites["runs"] == []

    status, updated = _request(
        base_url,
        f"/api/run-replay/{run_id}/favorite",
        method="PATCH",
        body={"favorite": True},
    )
    assert status == 200
    assert updated["run"]["run_id"] == run_id
    assert updated["run"]["favorite"] is True

    status, favorites = _request(base_url, "/api/run-workflows/runs?favorite=true")
    assert status == 200
    assert [run["run_id"] for run in favorites["runs"]] == [run_id]


@pytest.mark.parametrize(
    "body",
    [
        {"favorite": "true"},
        {"favorite": 1},
        {"favorite": True, "extra": False},
        [],
    ],
)
def test_workflow_favorite_patch_requires_one_boolean(workflow_api, body):
    base_url, run_id = workflow_api

    status, _ = _request(
        base_url,
        f"/api/run-replay/{run_id}/favorite",
        method="PATCH",
        body=body,
    )
    assert status == 400

    status, detail = _request(base_url, f"/api/run-replay/{run_id}")
    assert status == 200
    assert detail["favorite"] is False


def test_workflow_favorite_patch_returns_not_found_for_unknown_or_malformed_id(
    workflow_api,
):
    base_url, _ = workflow_api

    status, _ = _request(
        base_url,
        f"/api/run-replay/{'0' * 32}/favorite",
        method="PATCH",
        body={"favorite": True},
    )
    assert status == 404

    status, _ = _request(
        base_url,
        f"/api/run-replay/{'0' * 31}/favorite",
        method="PATCH",
        body={"favorite": True},
    )
    assert status == 404
