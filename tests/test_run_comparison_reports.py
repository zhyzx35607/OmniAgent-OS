import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_comparison import RunComparisonStore
from omniagent.run_comparison.report import render_run_comparison_report
from omniagent.run_replay.runner import create_run


def test_comparison_report_downloads_and_query_validation(tmp_path):
    manager = FolderTaskManager(tmp_path / "workspace")
    runs = manager.root / "run-replay"
    artifacts = manager.root / "run-replay-artifacts"
    workflow_paths = [tmp_path / "left.json", tmp_path / "right.json"]
    for workflow_path, workflow_id, value in zip(
        workflow_paths,
        ("left", "right"),
        ("Draft <script>alert(1)</script>", "Draft B"),
        strict=True,
    ):
        workflow_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "id": workflow_id,
                    "objective": f"Complete {workflow_id} release",
                    "tasks": [{
                        "id": "draft",
                        "payload": {
                            "operation": "copy",
                            "input": value,
                            "api_key": f"{workflow_id}-api-secret",
                            "notes": "password=hunter2 and Bearer abc123",
                            "token_count": 42,
                        },
                    }],
                }
            ),
            encoding="utf-8",
        )

    left_run = create_run(workflow_paths[0], runs=runs, artifacts=artifacts)
    right_run = create_run(workflow_paths[1], runs=runs, artifacts=artifacts)
    handler = type("RunComparisonReportHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    def get(path: str):
        try:
            with urlopen(Request(f"{base_url}{path}"), timeout=5) as response:
                return response.status, response.headers, response.read()
        except HTTPError as error:
            return error.code, error.headers, error.read()

    try:
        comparison = RunComparisonStore(runs, artifacts).compare(
            left_run["run_id"], right_run["run_id"]
        )
        query = urlencode({"left": left_run["run_id"], "right": right_run["run_id"]})
        status, headers, body = get(f"/api/run-replay/compare/report.md?{query}")
        content = body.decode("utf-8")
        assert status == 200
        assert headers["Content-Type"] == "text/markdown; charset=utf-8"
        assert headers["Content-Disposition"].endswith(
            f"workflow-run-comparison-{left_run['run_id']}-{right_run['run_id']}.md"
        )
        assert content == render_run_comparison_report(comparison)
        assert content.startswith("# 工作流运行比较报告")
        assert f"/run-replay/{left_run['run_id']}" in content
        assert "## 任务目标" in content
        assert "Complete left release" in content
        assert "Complete right release" in content
        assert "## 最终结果" in content
        assert "### 左侧运行最终结果" in content
        assert "Draft <script>alert(1)</script>" in content
        assert "left-api-secret" not in content
        assert "right-api-secret" not in content
        assert "hunter2" not in content
        assert "Bearer abc123" not in content
        assert '"token_count": 42' in content

        status, _, body = get("/api/run-replay/compare/report.md")
        assert status == 400
        assert json.loads(body)["error"] == "请提供唯一的 left 和 right 运行 ID。"

        invalid_query = urlencode({"left": "invalid", "right": right_run["run_id"]})
        status, _, body = get(f"/api/run-replay/compare/report.md?{invalid_query}")
        assert status == 400
        assert json.loads(body)["error"] == "运行 ID 格式无效。"

        missing_query = urlencode({"left": left_run["run_id"], "right": "f" * 32})
        status, _, body = get(f"/api/run-replay/compare/report.md?{missing_query}")
        assert status == 404
        assert json.loads(body)["error"] == "未找到此工作流运行。"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_failed_run_report_explains_missing_final_result(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow_paths = [tmp_path / "failed.json", tmp_path / "succeeded.json"]
    for workflow_path, workflow_id, fail_publish in zip(
        workflow_paths,
        ("failed", "succeeded"),
        (True, False),
        strict=True,
    ):
        tasks = [
            {"id": "research", "payload": {"operation": "copy", "input": "source"}},
            {
                "id": "publish",
                "depends_on": ["research"],
                "payload": {"operation": "append", "suffix": " [ready]"},
            },
            {
                "id": "archive",
                "depends_on": ["publish"],
                "payload": {"operation": "append", "suffix": " [archived]"},
            },
        ]
        if fail_publish:
            tasks[1]["required_capabilities"] = ["unavailable-publisher"]
        workflow_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "id": workflow_id,
                    "objective": "Publish and archive the release",
                    "tasks": tasks,
                }
            ),
            encoding="utf-8",
        )

    failed_run = create_run(workflow_paths[0], runs=runs, artifacts=artifacts)
    succeeded_run = create_run(workflow_paths[1], runs=runs, artifacts=artifacts)
    assert failed_run["status"] == "failed"
    assert succeeded_run["status"] == "succeeded"
    comparison = RunComparisonStore(runs, artifacts).compare(
        failed_run["run_id"], succeeded_run["run_id"]
    )
    report = render_run_comparison_report(comparison)

    assert comparison["steps"][0]["left"]["output"] == "source"
    assert comparison["final_result"]["left"] == {"status": "failed", "outputs": {}}
    assert comparison["final_result"]["right"] == {
        "status": "succeeded",
        "outputs": {"archive": "source [ready] [archived]"},
    }
    assert "## 任务目标" in report
    assert "Publish and archive the release" in report
    assert "## 最终结果" in report
    assert report.count("未生成最终结果。") == 1
    assert "source [ready] [archived]" in report
