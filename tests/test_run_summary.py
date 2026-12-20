import json
import time
from types import SimpleNamespace

from omniagent.run_replay import runner
from omniagent.run_replay.runner import create_run, render_run_summary, resume_run, show_run


def _create_summary_run(tmp_path, tasks):
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {"schema_version": 1, "id": "summary-workflow", "tasks": tasks},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return create_run(
        workflow,
        runs=tmp_path / "runs",
        artifacts=tmp_path / "artifacts",
    )


def test_run_summary_uses_saved_duration_and_final_successful_output(tmp_path):
    started_ns = time.monotonic_ns()
    created = _create_summary_run(
        tmp_path,
        [
            {"id": "draft", "payload": {"operation": "copy", "input": "初稿"}},
            {
                "id": "publish",
                "depends_on": ["draft"],
                "payload": {"operation": "prefix", "prefix": "发布结果："},
            },
        ],
    )
    elapsed_ms = (time.monotonic_ns() - started_ns) / 1_000_000
    record_path = tmp_path / "runs" / f"{created['run_id']}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    shown = show_run(
        created["run_id"], runs=tmp_path / "runs", artifacts=tmp_path / "artifacts"
    )

    assert isinstance(record["duration_ms"], (int, float))
    assert 0 <= record["duration_ms"] <= elapsed_ms
    assert created["duration_ms"] == shown["duration_ms"] == record["duration_ms"]

    summary = render_run_summary(shown)

    assert created["run_id"] in summary
    assert "成功（succeeded）" in summary
    assert "发布结果：初稿" in summary
    assert summary.count("初稿") == 1
    assert f"{record['duration_ms'] / 1000:.3f} 秒" in summary
    assert not summary.endswith("\n")


def test_run_summary_does_not_infer_legacy_duration_from_steps(tmp_path):
    created = _create_summary_run(
        tmp_path,
        [{"id": "publish", "payload": {"operation": "copy", "input": "历史成果"}}],
    )
    record_path = tmp_path / "runs" / f"{created['run_id']}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record.pop("duration_ms", None)
    for step in record["steps"].values():
        step["duration_ms"] = 90_000
    record_path.write_text(json.dumps(record), encoding="utf-8")

    shown = show_run(
        created["run_id"], runs=tmp_path / "runs", artifacts=tmp_path / "artifacts"
    )
    summary = render_run_summary(shown)

    assert shown.get("duration_ms") is None
    assert "未记录" in summary
    assert "90.000 秒" not in summary
    assert "历史成果" in summary


def test_failed_run_summary_preserves_output_and_redacts_credentials(tmp_path):
    created = _create_summary_run(
        tmp_path,
        [
            {
                "id": "produce",
                "payload": {
                    "operation": "copy",
                    "input": "report api_key=output-secret and Bearer bearer-secret",
                },
            },
            {
                "id": "unavailable",
                "required_capabilities": ["api_key=capability-secret"],
                "payload": {"operation": "copy", "input": "unused"},
            },
        ],
    )
    shown = show_run(
        created["run_id"], runs=tmp_path / "runs", artifacts=tmp_path / "artifacts"
    )
    summary = render_run_summary(shown)

    assert shown["status"] == "failed"
    assert "失败（failed）" in summary
    assert "成功（succeeded）" not in summary
    assert "report" in summary
    assert "missing capabilities" in summary
    assert "[redacted]" in summary
    for secret in ("output-secret", "bearer-secret", "capability-secret"):
        assert secret not in summary


def test_run_summary_truncates_long_output_after_redaction(tmp_path):
    created = _create_summary_run(
        tmp_path,
        [
            {
                "id": "publish",
                "payload": {
                    "operation": "copy",
                    "input": "开头 api_key=output-secret\n\t" + "正文 " * 4000 + "唯一尾部标记",
                },
            }
        ],
    )
    shown = show_run(
        created["run_id"], runs=tmp_path / "runs", artifacts=tmp_path / "artifacts"
    )

    summary = render_run_summary(shown)

    assert "开头 api_key=[redacted] 正文" in summary
    assert "output-secret" not in summary
    assert "唯一尾部标记" not in summary
    assert "…" in summary
    assert len(summary) < 1000


def test_resume_duration_accumulates_execution_without_counting_wait(tmp_path, monkeypatch):
    clock_ns = 1_000_000_000
    execution_ns = 125_000_000
    write_workflow_file = runner._write_workflow_file

    def timed_write_workflow_file(*args, **kwargs):
        nonlocal clock_ns
        clock_ns += execution_ns
        return write_workflow_file(*args, **kwargs)

    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic_ns=lambda: clock_ns))
    monkeypatch.setattr(runner, "_write_workflow_file", timed_write_workflow_file)
    monkeypatch.chdir(tmp_path)
    blocked_directory = tmp_path / "workflow-output"
    blocked_directory.write_text("temporary blocker", encoding="utf-8")
    created = _create_summary_run(
        tmp_path,
        [
            {
                "id": "publish",
                "payload": {
                    "operation": "write_file",
                    "filename": "result.txt",
                    "input": "resume result",
                },
            }
        ],
    )
    assert created["status"] == "failed"
    assert created["duration_ms"] == 125.0

    wait_started_ns = runner.time.monotonic_ns()
    clock_ns += 250_000_000
    wait_ms = (runner.time.monotonic_ns() - wait_started_ns) / 1_000_000
    execution_ns = 75_000_000
    blocked_directory.unlink()
    resumed = resume_run(
        created["run_id"], runs=tmp_path / "runs", artifacts=tmp_path / "artifacts"
    )

    assert resumed["status"] == "succeeded"
    assert resumed["duration_ms"] >= created["duration_ms"]
    assert resumed["duration_ms"] - created["duration_ms"] == 75.0
    assert resumed["duration_ms"] - created["duration_ms"] < wait_ms - 50
    record_path = tmp_path / "runs" / f"{created['run_id']}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    shown = show_run(
        created["run_id"], runs=tmp_path / "runs", artifacts=tmp_path / "artifacts"
    )

    assert resumed["duration_ms"] == shown["duration_ms"] == record["duration_ms"] == 200.0
    assert (
        blocked_directory / created["run_id"] / "result.txt"
    ).read_text(encoding="utf-8") == "resume result"
