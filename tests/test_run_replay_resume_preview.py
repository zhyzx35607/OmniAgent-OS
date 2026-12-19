import json
from io import StringIO

import pytest

from omniagent.run_replay.cli import main as run_replay_main
from omniagent.run_replay.runner import create_run, preview_resume_run, show_run


def _tree_snapshot(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_resume_preview_reports_plan_without_mutating_saved_run(
    tmp_path, monkeypatch, capsys
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "resume-preview",
                "tasks": [
                    {
                        "id": "finish",
                        "depends_on": ["write_report"],
                        "payload": {"operation": "append", "suffix": " [complete]"},
                    },
                    {
                        "id": "write_report",
                        "depends_on": ["prepare"],
                        "payload": {
                            "operation": "write_file",
                            "filename": "report.txt",
                        },
                    },
                    {
                        "id": "prepare",
                        "payload": {"operation": "copy", "input": "Source text"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    blocker = tmp_path / "workflow-output"
    blocker.write_text("temporarily blocks workflow output", encoding="utf-8")
    run = create_run(workflow, runs=runs, artifacts=artifacts)

    detail_before = show_run(run["run_id"], runs=runs, artifacts=artifacts)
    record_path = runs / f"{run['run_id']}.json"
    record_before = record_path.read_bytes()
    runs_before = _tree_snapshot(runs)
    artifacts_before = _tree_snapshot(artifacts)

    preview = preview_resume_run(run["run_id"], runs=runs)

    assert preview["run_id"] == run["run_id"]
    assert preview["source_status"] == "failed"
    assert preview["failed_steps"][0]["step_id"] == "write_report"
    assert preview["failed_steps"][0]["reason"] == detail_before["失败步骤"][0]["错误"]
    assert preview["completed_steps"] == ["prepare"]
    assert preview["next_steps"] == ["finish"]
    assert preview["execute_steps"] == ["write_report", "finish"]
    assert preview["reuse_steps"] == ["prepare"]
    assert record_path.read_bytes() == record_before
    assert _tree_snapshot(runs) == runs_before
    assert _tree_snapshot(artifacts) == artifacts_before
    assert show_run(run["run_id"], runs=runs, artifacts=artifacts) == detail_before

    assert run_replay_main(
        [
            "resume",
            run["run_id"],
            "--preview",
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ]
    ) == 0
    preview_text = capsys.readouterr().out
    assert "续跑计划预览（只读）" in preview_text
    assert detail_before["失败步骤"][0]["错误"] in preview_text
    assert "本次将执行的步骤（失败步骤及其下游）" in preview_text
    assert "write_report" in preview_text
    assert "finish" in preview_text
    assert "已完成并保留的步骤（不会重新执行）" in preview_text
    assert "prepare" in preview_text
    assert record_path.read_bytes() == record_before
    assert _tree_snapshot(runs) == runs_before
    assert _tree_snapshot(artifacts) == artifacts_before

    with pytest.raises(SystemExit) as result:
        run_replay_main(["resume", "--help"])

    assert result.value.code == 0
    help_text = capsys.readouterr().out
    assert "RUN_ID=替换为失败运行编号" in help_text
    assert 'omniagent run-replay resume "$RUN_ID" --preview' in help_text
    assert 'omniagent run-replay resume "$RUN_ID"' in help_text
    assert 'omniagent run-replay resume "$RUN_ID" --yes' in help_text


def test_resume_requires_confirmation_and_can_be_cancelled_without_changes(
    tmp_path, monkeypatch, capsys
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "resume-confirmation",
                "tasks": [
                    {"id": "prepare", "payload": {"operation": "copy", "input": "保留成果"}},
                    {
                        "id": "write_report",
                        "depends_on": ["prepare"],
                        "payload": {"operation": "write_file", "filename": "report.txt"},
                    },
                    {
                        "id": "finish",
                        "depends_on": ["write_report"],
                        "payload": {"operation": "append", "suffix": "已完成"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    blocker = tmp_path / "workflow-output"
    blocker.write_text("temporarily blocks workflow output", encoding="utf-8")
    run = create_run(workflow, runs=runs, artifacts=artifacts)
    record_path = runs / f"{run['run_id']}.json"
    record_before = record_path.read_bytes()
    runs_before = _tree_snapshot(runs)
    artifacts_before = _tree_snapshot(artifacts)

    monkeypatch.setattr("sys.stdin", StringIO("no\n"))
    assert run_replay_main(
        ["resume", run["run_id"], "--runs", str(runs), "--artifacts", str(artifacts)]
    ) == 0
    cancelled_output = capsys.readouterr()
    cancelled = json.loads(cancelled_output.out)
    prompt = cancelled_output.err

    assert cancelled == {"cancelled": True, "run_id": run["run_id"]}
    assert "失败步骤（确认后将重试）" in prompt
    assert "本次将执行的步骤（失败步骤及其下游）" in prompt
    assert "已完成并保留的步骤（不会重新执行）" in prompt
    assert "确认重试上述失败步骤并继续？[y/N]" in prompt
    assert record_path.read_bytes() == record_before
    assert _tree_snapshot(runs) == runs_before
    assert _tree_snapshot(artifacts) == artifacts_before

    blocker.unlink()
    monkeypatch.setattr("sys.stdin", StringIO("yes\n"))
    assert run_replay_main(
        ["resume", run["run_id"], "--runs", str(runs), "--artifacts", str(artifacts)]
    ) == 0
    resume_output = capsys.readouterr()
    resumed = json.loads(resume_output.out)

    assert resumed["run_id"] == run["run_id"]
    assert resumed["status"] == "succeeded"
    assert "恢复进度：步骤 finish，状态：成功" in resume_output.err


@pytest.mark.parametrize(
    ("status", "message"),
    [
        ("running", "仍在运行中，不能重复续跑"),
        ("succeeded", "已完成，无需续跑"),
    ],
)
def test_resume_rejects_running_or_completed_runs_with_chinese_guidance(
    tmp_path, status, message, capsys
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "resume-terminal-state",
                "tasks": [{"id": "done", "payload": {"operation": "copy", "input": "完成"}}],
            }
        ),
        encoding="utf-8",
    )
    run = create_run(workflow, runs=runs, artifacts=artifacts)
    record_path = runs / f"{run['run_id']}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["status"] = status
    record_path.write_text(json.dumps(record), encoding="utf-8")

    result = run_replay_main(
        ["resume", run["run_id"], "--runs", str(runs), "--artifacts", str(artifacts)]
    )

    assert result == 2
    assert message in capsys.readouterr().err
