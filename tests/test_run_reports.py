from pathlib import Path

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
    assert "<details><summary>输入</summary>" in markdown
    assert "<details><summary>输出</summary>" in markdown
    assert "18 June" in markdown
    assert final_output in markdown
    assert "18 June" in html_report
    assert 'href="#step-1"' in html_report
    assert 'href="#steps"' in html_report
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
    assert "&lt;script&gt;step failed&lt;/script&gt;" in html_report
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_report
    assert "<script>" not in html_report
