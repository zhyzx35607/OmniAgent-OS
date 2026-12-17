import json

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
    assert "待执行步骤（失败步骤及其下游）——正式续跑时将重新执行" in preview_text
    assert "write_report" in preview_text
    assert "finish" in preview_text
    assert "复用的成功步骤（不会重新执行）" in preview_text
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
