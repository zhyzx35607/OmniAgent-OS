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


def test_run_logs_http_levels_filter_in_source_order_and_reject_duplicates(tmp_path):
    runs = tmp_path / "workspace" / "run-replay"
    artifacts = tmp_path / "workspace" / "run-replay-artifacts"
    workflow_path = tmp_path / "levels-workflow.json"
    statuses_and_levels = [
        ("failed", "error"),
        ("timed_out", "error"),
        ("rejected", "error"),
        ("skipped", "warning"),
        ("cancelled", "warning"),
        ("awaiting_approval", "warning"),
        ("awaiting_input", "warning"),
        ("succeeded", "info"),
        ("pending", "info"),
        ("custom_status", "info"),
    ]
    workflow_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "levels-workflow",
                "tasks": [
                    {
                        "id": f"step-{index:02d}",
                        "depends_on": [f"step-{index - 1:02d}"] if index > 1 else [],
                        "payload": {
                            "operation": "copy",
                            "input": f"unique-level-input-{status}",
                        },
                    }
                    for index, (status, _level) in enumerate(statuses_and_levels, start=1)
                ],
            }
        ),
        encoding="utf-8",
    )
    run = create_run(workflow_path, runs=runs, artifacts=artifacts)
    record_path = runs / f"{run['run_id']}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    step_ids = []
    for index, (status, _level) in enumerate(statuses_and_levels, start=1):
        step_id = f"step-{index:02d}"
        record["steps"][step_id]["status"] = status
        step_ids.append(step_id)
    record_path.write_text(json.dumps(record), encoding="utf-8")

    manager = FolderTaskManager(tmp_path / "workspace")
    handler = type("RunLogLevelsHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}/api/run-replay/{run['run_id']}/logs"

    def get(query: str = "") -> tuple[int, object]:
        url = endpoint if not query else f"{endpoint}?{query}"
        try:
            with urlopen(Request(url), timeout=5) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    try:
        status, payload = get()
        assert status == 200
        assert [step["step_id"] for step in payload["steps"]] == step_ids
        assert [step["level"] for step in payload["steps"]] == [
            level for _step_status, level in statuses_and_levels
        ]

        status, payload = get("level=warning")
        assert status == 200
        assert [step["step_id"] for step in payload["steps"]] == step_ids[3:7]

        status, payload = get(
            "level=warning&status=cancelled&keyword=unique-level-input-cancelled"
        )
        assert status == 200
        assert payload["match_count"] == 1
        assert [step["step_id"] for step in payload["steps"]] == [step_ids[4]]
        assert payload["steps"][0]["level"] == "warning"
        assert payload["filters"] == {
            "step_ids": [],
            "status": "cancelled",
            "keywords": ["unique-level-input-cancelled"],
            "level": "warning",
        }

        status, payload = get("level=error&keyword=does-not-match")
        assert status == 200
        assert payload["match_count"] == 0
        assert payload["steps"] == []

        status, payload = get("level=error&level=warning")
        assert status == 400
        assert payload["error"] == "level 筛选条件只能提供一次。"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_run_report_markdown_download_filters_steps_and_preserves_run_context(tmp_path):
    runs = tmp_path / "workspace" / "run-replay"
    artifacts = tmp_path / "workspace" / "run-replay-artifacts"
    workflow_path = tmp_path / "filtered-report-workflow.json"
    secret = "demo-sensitive-value-0123456789"
    workflow_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "filtered-report-workflow",
                "tasks": [
                    {
                        "id": step_id,
                        "payload": {
                            "operation": "copy",
                            "input": input_value,
                        },
                    }
                    for step_id, input_value in (
                        (
                            "selected-failure",
                            {
                                "message": "incident-42 selected report input",
                                "api_key": secret,
                            },
                        ),
                        ("other-failure", "other-failure-context"),
                        ("successful-step", "successful report input"),
                    )
                ],
            }
        ),
        encoding="utf-8",
    )
    run = create_run(workflow_path, runs=runs, artifacts=artifacts)
    created_at = "2026-02-03T04:05:06+00:00"
    record_path = runs / f"{run['run_id']}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["created_at"] = created_at
    record["status"] = "failed"
    outcomes_by_step = {
        outcome["task_id"]: outcome
        for outcome in record["outcomes"]["outcomes"]
    }
    for step_id, error in (
        (
            "selected-failure",
            "incident-42 ownership-check password=report-secret-value",
        ),
        ("other-failure", "other-failure-context error"),
    ):
        record["steps"][step_id]["status"] = "failed"
        outcomes_by_step[step_id]["state"] = "failed"
        outcomes_by_step[step_id]["error"] = error
        record["steps"][step_id]["error"] = error
    record["steps"]["selected-failure"]["duration_ms"] = 321
    record_path.write_text(json.dumps(record), encoding="utf-8")

    manager = FolderTaskManager(tmp_path / "workspace")
    handler = type("RunReportHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}/api/run-replay/{run['run_id']}/report.md"

    def get(query: list[tuple[str, str]]) -> tuple[int, str, str, str]:
        url = f"{endpoint}?{urlencode(query)}"
        with urlopen(Request(url), timeout=5) as response:
            return (
                response.status,
                response.read().decode("utf-8"),
                response.headers.get("content-type", ""),
                response.headers.get("content-disposition", ""),
            )

    try:
        status, report, content_type, content_disposition = get(
            [
                ("step", "selected-failure"),
                ("status", "failed"),
                ("level", "error"),
                ("keyword", "incident-42"),
                ("keyword", "ownership-check"),
            ]
        )
        assert status == 200
        assert content_type == "text/markdown; charset=utf-8"
        assert "attachment" in content_disposition
        assert f"workflow-run-{run['run_id']}.md" in content_disposition
        assert run["run_id"] in report
        assert created_at in report
        assert "- 状态：失败" in report
        assert "### 第 1 步：selected-failure" in report
        selected_failure_report = report.split(
            "### 第 1 步：selected-failure", 1
        )[1].split("\n### ", 1)[0]
        assert "- 耗时：321 毫秒" in selected_failure_report
        assert "- 失败说明：" in selected_failure_report
        assert "incident-42 ownership-check" in selected_failure_report
        assert "other-failure-context" in report
        assert "successful-step" not in report
        assert secret not in report
        assert "report-secret-value" not in report

        status, report, content_type, _content_disposition = get(
            [("keyword", "no-report-step-matches-this")]
        )
        assert status == 200
        assert content_type == "text/markdown; charset=utf-8"
        assert run["run_id"] in report
        assert created_at in report
        assert "- 状态：失败" in report
        assert "other-failure-context" in report
        assert "未找到符合条件的步骤。" in report
        assert "### 第 1 步：" not in report
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
