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
