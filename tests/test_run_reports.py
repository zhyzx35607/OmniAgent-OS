import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import urlopen

import pytest

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_replay.runner import create_run, show_run
from omniagent.run_reports import render_run_report, render_timeline_report


def test_reports_match_a_completed_workflow_run(tmp_path):
    workflow_path = Path(__file__).resolve().parents[1] / "examples/run-replay/workflow.json"
    run = create_run(
        workflow_path,
        runs=tmp_path / "runs",
        artifacts=tmp_path / "artifacts",
    )
    detail = show_run(
        run["run_id"],
        runs=tmp_path / "runs",
        artifacts=tmp_path / "artifacts",
    )

    markdown = render_run_report(detail)
    html_report = render_run_report(detail, "html")
    final_output = detail["steps"][-1]["output"]

    assert detail["status"] == "succeeded"
    assert "[运行输入](#运行输入)" in markdown
    assert "[步骤](#步骤)" in markdown
    assert "[第 1 步：" in markdown and "(#step-1)" in markdown
    assert "[最终结果](#最终结果)" in markdown
    assert "<details><summary>输入</summary>" in markdown
    assert "<details><summary>输出</summary>" in markdown
    assert "18 June" in markdown
    assert final_output in markdown
    assert "18 June" in html_report
    assert '<a href="#inputs">运行输入</a>' in html_report
    assert 'href="#step-1"' in html_report
    assert 'href="#steps"' in html_report
    assert '<a href="#final-result">最终结果</a>' in html_report
    assert "<details><summary>输入</summary>" in html_report
    assert "<details><summary>输出</summary>" in html_report
    assert final_output in html_report
    assert "毫秒" in markdown


def test_failed_report_explains_the_step_and_escapes_html():
    detail = {
        "run_id": "run-1",
        "status": "failed",
        "error": "执行失败",
        "workflow": {"id": "sample", "name": "示例工作流"},
        "steps": [{
            "step_id": "unsafe <step>",
            "status": "failed",
            "duration_ms": 12,
            "input": {"payload": {"input": "<script>alert(1)</script>"}},
            "output": None,
            "error": "<script>step failed</script>",
        }],
    }

    markdown = render_run_report(detail)
    html_report = render_run_report(detail, "html")

    assert "失败说明" in markdown
    assert "运行失败，未生成最终结果" in markdown
    assert "<script>step failed</script>" in markdown
    assert "失败说明" in html_report
    assert "<details><summary>输入</summary>" in html_report
    assert "<details><summary>输出</summary>" in html_report
    assert "&lt;script&gt;step failed&lt;/script&gt;" in html_report
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_report
    assert "<script>" not in html_report


def test_timeline_report_orders_attempts_and_explains_missing_data():
    timeline = {
        "run_id": "run-timeline",
        "status": "succeeded",
        "steps": [
            {
                "step_id": "generate",
                "status": "succeeded",
                "start_order": 2,
                "attempt": 2,
                "step_started_at": "2026-12-22T10:00:02Z",
                "duration_ms": 25,
            },
            {
                "step_id": "generate",
                "status": "failed",
                "start_order": 1,
                "attempt": 1,
                "step_started_at": "2026-12-22T10:00:00Z",
                "duration_ms": 10,
            },
            {"step_id": "skipped", "status": "skipped"},
            {
                "step_id": "unsafe-step",
                "status": "succeeded",
                "start_order": 3,
                "attempt": 1,
                "step_started_at": "Authorization: Bearer timeline-secret-sentinel",
                "duration_ms": 5,
            },
        ],
        "missing_steps": ["not-started"],
    }

    report = render_timeline_report(timeline)

    assert report.index("| 1 | generate | 1 | 失败（failed）") < report.index(
        "| 2 | generate | 2 | 成功（succeeded）"
    )
    assert "2026-12-22T10:00:00Z" in report
    assert "0.010 秒" in report
    assert "not-started" in report
    assert "skipped：顺序、尝试编号、开始时间、耗时" in report
    assert "[redacted]" in report
    assert "timeline-secret-sentinel" not in report


def test_report_shows_each_attempt_for_a_retried_step():
    detail = {
        "run_id": "run-retry",
        "status": "succeeded",
        "workflow": {"id": "sample", "name": "重试工作流"},
        "steps": [{
            "step_id": "generate",
            "status": "succeeded",
            "output": {"answer": "Recovered result"},
        }],
        "retries": [
            {
                "attempt": 1,
                "step_id": "generate",
                "kind": "original",
                "status": "failed",
                "output": {"partial": "First attempt output"},
                "error": "Temporary failure",
                "started_at": "2026-12-14T10:00:00Z",
                "finished_at": "2026-12-14T10:00:01Z",
            },
            {
                "attempt": 2,
                "step_id": "generate",
                "kind": "retry",
                "status": "succeeded",
                "output": {"answer": "Recovered result"},
                "error": None,
                "started_at": "2026-12-14T10:00:02Z",
                "finished_at": "2026-12-14T10:00:03Z",
            },
        ],
    }

    markdown = render_run_report(detail)
    html_report = render_run_report(detail, "html")

    assert "第 1 次尝试（原始执行）：失败" in markdown
    assert "Temporary failure" in markdown
    assert "First attempt output" in markdown
    assert "第 2 次尝试（重试）：成功" in markdown
    assert "Recovered result" in markdown
    assert "2026-12-14T10:00:00Z" in markdown
    assert "第 1 次尝试（原始执行）：失败" in html_report
    assert "Temporary failure" in html_report
    assert "First attempt output" in html_report
    assert "第 2 次尝试（重试）：成功" in html_report
    assert "Recovered result" in html_report
    assert "2026-12-14T10:00:03Z" in html_report


def test_report_includes_task_goal_from_run_task_or_workflow_metadata():
    cases = (
        ({"objective": "Run objective"}, "Run objective"),
        ({"task": {"description": "Task description"}}, "Task description"),
        ({"workflow": {"goal": "Workflow goal"}}, "Workflow goal"),
    )
    for detail, expected_goal in cases:
        markdown = render_run_report(detail)
        html_report = render_run_report(detail, "html")

        assert "## 任务目标" in markdown
        assert expected_goal in markdown
        assert '<h2 id="task-goal">任务目标</h2>' in html_report
        assert expected_goal in html_report


def test_report_supports_stage_results_and_final_output():
    detail = {
        "status": "succeeded",
        "stage_results": {
            "research": {"status": "succeeded", "result": "Research result"},
        },
        "final_result": "Other final result",
        "result": "Fallback result",
        "final_output": "Preferred final output",
    }

    markdown = render_run_report(detail)
    html_report = render_run_report(detail, "html")

    assert "### 第 1 步：research" in markdown
    assert "Research result" in markdown
    assert "Preferred final output" in markdown
    assert "Other final result" not in markdown
    assert "Fallback result" not in markdown
    assert "Research result" in html_report
    assert "Preferred final output" in html_report
    assert "Other final result" not in html_report
    assert "Fallback result" not in html_report


def test_report_supports_stages_as_a_step_fallback():
    detail = {
        "stages": [{
            "stage_id": "draft",
            "status": "succeeded",
            "result": "Draft result",
        }],
    }

    markdown = render_run_report(detail)

    assert "### 第 1 步：draft" in markdown
    assert "Draft result" in markdown


@pytest.mark.parametrize("output", [None, "", {}, []], ids=["null", "text", "object", "list"])
def test_report_explains_empty_stage_outputs(output):
    detail = {
        "status": "succeeded",
        "stage_results": {"draft": {"status": "succeeded", "result": output}},
    }

    for report_format in ("markdown", "html"):
        report = render_run_report(detail, report_format)

        assert "第 1 步：draft" in report
        assert "<details><summary>输出</summary>" in report
        assert "此步骤尚无输出结果。" in report
        assert "最后一个成功步骤尚无输出，未生成最终结果。" in report


@pytest.mark.parametrize("status", ["running", "cancelled", "failed", "awaiting_input"])
def test_report_does_not_promote_partial_outputs_for_unfinished_or_failed_runs(status):
    detail = {
        "status": status,
        "steps": [{"step_id": "draft", "status": "succeeded", "output": "阶段中间产物"}],
    }

    for report_format, final_heading in (
        ("markdown", "## 最终结果"),
        ("html", '<h2 id="final-result">最终结果</h2>'),
    ):
        report = render_run_report(detail, report_format)
        final_section = report.split(final_heading, 1)[1]

        assert "阶段中间产物" in report
        assert "阶段中间产物" not in final_section
        assert "未生成最终结果" in final_section


def test_report_does_not_infer_completion_when_later_steps_are_unfinished():
    detail = {
        "steps": [
            {"step_id": "draft", "status": "succeeded", "output": "阶段中间产物"},
            {"step_id": "publish", "status": "running"},
        ],
    }

    for report_format in ("markdown", "html"):
        report = render_run_report(detail, report_format)

        assert "阶段中间产物" in report
        assert "步骤尚未全部完成，未生成最终结果。" in report


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        ({"final_output": None, "final_result": "明确最终结果"}, "明确最终结果"),
        ({"final_output": {}, "final_result": "", "result": "结果别名"}, "结果别名"),
        ({"final_output": None, "final_result": [], "result": {}}, "最后阶段结果"),
    ],
)
def test_report_falls_back_past_empty_explicit_final_results(results, expected):
    detail = {
        "status": "succeeded",
        "steps": [{"status": "succeeded", "output": "最后阶段结果"}],
        **results,
    }

    for report_format, final_heading in (
        ("markdown", "## 最终结果"),
        ("html", '<h2 id="final-result">最终结果</h2>'),
    ):
        report = render_run_report(detail, report_format)
        final_section = report.split(final_heading, 1)[1]

        assert expected in final_section
        assert "未生成最终结果" not in final_section


@pytest.mark.parametrize("output", [0, False])
def test_report_keeps_zero_and_false_as_valid_outputs(output):
    detail = {
        "status": "succeeded",
        "final_output": output,
        "steps": [{"status": "succeeded", "output": output}],
    }

    markdown = render_run_report(detail)
    html_report = render_run_report(detail, "html")
    serialized = json.dumps(output)

    assert f"## 最终结果\n\n```text\n{serialized}\n```" in markdown
    assert f'<h2 id="final-result">最终结果</h2><pre>{serialized}</pre>' in html_report
    for report in (markdown, html_report):
        assert "此步骤尚无输出结果" not in report
        assert "未生成最终结果" not in report


def test_report_redacts_secrets_without_redacting_token_metrics():
    detail = {
        "inputs": {
            "api_key": "top-secret-key",
            "notes": "password=hunter2 and Bearer abc123",
            "token_count": 42,
        },
        "steps": [{
            "status": "succeeded",
            "output": {"credential": "another-secret", "message": "safe result"},
        }],
    }

    for report_format in ("markdown", "html"):
        report = render_run_report(detail, report_format)

        assert "top-secret-key" not in report
        assert "hunter2" not in report
        assert "Bearer abc123" not in report
        assert "another-secret" not in report
        assert "safe result" in report
        assert "42" in report


def test_report_preserves_ordinary_assignments_and_author_fields():
    detail = {
        "inputs": {"author": "Alice"},
        "steps": [
            {
                "status": "succeeded",
                "output": "VERSION=preview token_count=17 API_TOKEN=hidden-value",
            }
        ],
    }

    report = render_run_report(detail)

    assert "Alice" in report
    assert "VERSION=preview" in report
    assert "token_count=17" in report
    assert "hidden-value" not in report


def test_report_handles_non_string_mapping_keys():
    detail = {"inputs": {("custom", "key"): "value"}}

    assert "value" in render_run_report(detail)


def test_run_detail_page_and_report_downloads(tmp_path):
    manager = FolderTaskManager(tmp_path / "workspace")
    workflow_path = Path(__file__).resolve().parents[1] / "examples/run-replay/workflow.json"
    run = create_run(
        workflow_path,
        runs=manager.root / "run-replay",
        artifacts=manager.root / "run-replay-artifacts",
    )
    handler = type("RunReportHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        with urlopen(f"{base_url}/run-replay/{run['run_id']}", timeout=5) as response:
            page = response.read().decode("utf-8")
            assert response.status == 200
            assert 'id="run-report-markdown"' in page
            assert 'id="run-report-html"' in page
            assert 'download' in page

        with urlopen(f"{base_url}/api/run-replay/{run['run_id']}", timeout=5) as response:
            detail = json.loads(response.read())
            assert response.status == 200
            assert detail["run_id"] == run["run_id"]

        for extension, report_format, media_type in (
            ("md", "markdown", "text/markdown; charset=utf-8"),
            ("html", "html", "text/html; charset=utf-8"),
        ):
            with urlopen(
                f"{base_url}/api/run-replay/{run['run_id']}/report.{extension}", timeout=5
            ) as response:
                content = response.read().decode("utf-8")
                assert response.status == 200
                assert response.headers["Content-Type"] == media_type
                assert response.headers["Content-Disposition"].endswith(
                    f"workflow-run-{run['run_id']}.{extension}"
                )
                assert content == render_run_report(detail, report_format)
                assert "The launch is scheduled for 18 June." in content
                assert "Launch update: The launch is scheduled for 18 June." in content
                if extension == "html":
                    assert content.startswith("<!doctype html>")
                    assert '<a href="#inputs">运行输入</a>' in content
                    assert '<a href="#final-result">最终结果</a>' in content
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
