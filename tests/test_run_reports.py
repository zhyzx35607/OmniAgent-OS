import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_replay.runner import create_run, show_run
from omniagent.run_reports import render_run_report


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
