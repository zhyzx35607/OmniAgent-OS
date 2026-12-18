from __future__ import annotations

import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_comparison import RunComparisonStore
from omniagent.run_replay.runner import create_run


def test_run_comparison_http_compares_saved_workflows_and_validates_ids(tmp_path):
    runs = tmp_path / "workspace" / "run-replay"
    artifacts = tmp_path / "workspace" / "run-replay-artifacts"
    workflow_paths = [tmp_path / "left.json", tmp_path / "right.json"]
    for workflow_path, workflow_id, value in zip(
        workflow_paths,
        ("left-workflow", "right-workflow"),
        ("Draft A", "Draft B"),
        strict=True,
    ):
        workflow_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "id": workflow_id,
                    "tasks": [
                        {"id": "draft", "payload": {"operation": "copy", "input": value}}
                    ],
                }
            ),
            encoding="utf-8",
        )

    left_run = create_run(workflow_paths[0], runs=runs, artifacts=artifacts)
    right_run = create_run(workflow_paths[1], runs=runs, artifacts=artifacts)
    manager = FolderTaskManager(tmp_path / "workspace")
    handler = type("RunComparisonHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}/api/run-replay/compare"

    def get(query: dict[str, str] | None = None) -> tuple[int, dict[str, object]]:
        url = endpoint if query is None else f"{endpoint}?{urlencode(query)}"
        try:
            with urlopen(Request(url), timeout=5) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    try:
        status, payload = get(
            {"left": left_run["run_id"], "right": right_run["run_id"]}
        )
        assert status == 200
        comparison = payload["comparison"]
        expected = RunComparisonStore(runs, artifacts).compare(
            left_run["run_id"], right_run["run_id"]
        )
        assert comparison == expected
        assert comparison["left"]["run_id"] == left_run["run_id"]
        assert comparison["right"]["run_id"] == right_run["run_id"]
        assert comparison["steps"][0]["step_id"] == "draft"
        assert comparison["steps"][0]["change"] == "changed"

        status, payload = get()
        assert status == 400
        assert payload["error"] == "请提供唯一的 left 和 right 运行 ID。"

        status, payload = get({"left": "invalid", "right": right_run["run_id"]})
        assert status == 400
        assert payload["error"] == "运行 ID 格式无效。"

        status, payload = get(
            {"left": left_run["run_id"], "right": "f" * 32}
        )
        assert status == 404
        assert payload["error"] == "未找到此工作流运行。"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_run_logs_http_route_filters_exports_and_returns_empty_results(tmp_path):
    runs = tmp_path / "workspace" / "run-replay"
    artifacts = tmp_path / "workspace" / "run-replay-artifacts"
    workflow_path = tmp_path / "logs-workflow.json"
    workflow_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "logs-workflow",
                "tasks": [
                    {
                        "id": "draft",
                        "payload": {
                            "operation": "copy",
                            "input": "Issue 113 unique log body",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    run = create_run(workflow_path, runs=runs, artifacts=artifacts)
    manager = FolderTaskManager(tmp_path / "workspace")
    handler = type("RunLogsHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    def get(path: str) -> tuple[int, object, str]:
        try:
            with urlopen(Request(base + path), timeout=5) as response:
                body = response.read()
                content_type = response.headers.get("content-type", "")
                if "json" in content_type:
                    return response.status, json.loads(body), content_type
                return response.status, body.decode("utf-8"), content_type
        except HTTPError as error:
            body = error.read()
            return error.code, json.loads(body), error.headers.get("content-type", "")

    try:
        logs_path = f"/api/run-replay/{run['run_id']}/logs"
        status, payload, content_type = get(logs_path)
        assert status == 200
        assert content_type == "application/json; charset=utf-8"
        assert payload["run_id"] == run["run_id"]
        assert payload["match_count"] == 1
        assert payload["steps"][0]["step_id"] == "draft"

        status, payload, _ = get(
            f"{logs_path}?step=draft&keyword=Issue+113+unique"
        )
        assert status == 200
        assert payload["match_count"] == 1
        assert payload["filters"] == {
            "step_ids": ["draft"],
            "status": None,
            "keywords": ["Issue 113 unique"],
        }

        status, payload, _ = get(f"{logs_path}?keyword=does-not-match")
        assert status == 200
        assert payload["match_count"] == 0
        assert payload["steps"] == []

        status, payload, content_type = get(f"{logs_path}.json?keyword=does-not-match")
        assert status == 200
        assert "application/json" in content_type
        assert payload["match_count"] == 0
        assert payload["steps"] == []

        status, payload, content_type = get(f"{logs_path}.md?keyword=does-not-match")
        assert status == 200
        assert content_type == "text/markdown; charset=utf-8"
        assert "未找到符合条件的步骤。" in payload

        status, payload, _ = get(f"{logs_path}?status=ok&status=failed")
        assert status == 400
        assert payload["error"] == "status 筛选条件只能提供一次。"

        status, payload, _ = get(f"/api/run-replay/{'f' * 32}/logs")
        assert status == 404
        assert payload["error"] == "未找到此工作流运行。"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
