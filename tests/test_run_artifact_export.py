import json
from pathlib import Path

import pytest

from omniagent.run_replay.runner import create_run, export_run_artifacts


def _create_run(tmp_path, monkeypatch, tasks):
    monkeypatch.chdir(tmp_path)
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps({"schema_version": 1, "id": "artifact-export", "tasks": tasks}),
        encoding="utf-8",
    )
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    run = create_run(workflow, runs=runs, artifacts=artifacts)
    return run, runs, artifacts


def test_export_run_artifacts_writes_saved_content_and_explanation(
    tmp_path, monkeypatch
):
    filename = "report.txt"
    content = "Generated report contents"
    run, runs, artifacts = _create_run(
        tmp_path,
        monkeypatch,
        [{
            "id": "write_report",
            "payload": {
                "operation": "write_file",
                "filename": filename,
                "input": content,
            },
        }],
    )
    original_file = tmp_path / "workflow-output" / run["run_id"] / filename
    assert original_file.read_text(encoding="utf-8") == content
    original_file.unlink()

    output_directory = tmp_path / "exported"
    result = export_run_artifacts(
        run["run_id"],
        runs=runs,
        artifacts=artifacts,
        output_directory=output_directory,
    )

    assert result["run_id"] == run["run_id"]
    assert Path(result["output_directory"]) == output_directory
    assert result["artifact_count"] == 1
    assert len(result["artifacts"]) == 1
    artifact = result["artifacts"][0]
    assert artifact["task_id"] == "write_report"
    assert artifact["filename"] == filename
    artifact_path = Path(artifact["path"])
    if not artifact_path.is_absolute():
        artifact_path = output_directory / artifact_path
    assert artifact_path.resolve() == (output_directory / filename).resolve()
    assert artifact_path.read_text(encoding="utf-8") == content

    explanation_name = "运行产物说明.md"
    assert set(result["files"]) == {filename, explanation_name}
    explanation = (output_directory / explanation_name).read_text(encoding="utf-8")
    assert filename in explanation
    assert run["run_id"] in explanation


def test_export_run_artifacts_explains_when_run_has_no_file_outputs(
    tmp_path, monkeypatch
):
    run, runs, artifacts = _create_run(
        tmp_path,
        monkeypatch,
        [{"id": "copy_text", "payload": {"operation": "copy", "input": "No file"}}],
    )
    output_directory = tmp_path / "empty-export"

    result = export_run_artifacts(
        run["run_id"],
        runs=runs,
        artifacts=artifacts,
        output_directory=output_directory,
    )

    assert result["artifact_count"] == 0
    assert result["artifacts"] == []
    explanation_name = "运行产物说明.md"
    assert result["files"] == [explanation_name]
    explanation = (output_directory / explanation_name).read_text(encoding="utf-8")
    assert run["run_id"] in explanation
    assert any(
        hint in explanation
        for hint in ("暂无", "没有", "未生成", "无可导出", "无成果")
    )


def test_export_run_artifacts_rejects_missing_run_record(tmp_path):
    with pytest.raises(ValueError, match="was not found"):
        export_run_artifacts(
            "f" * 32,
            runs=tmp_path / "runs",
            artifacts=tmp_path / "artifacts",
            output_directory=tmp_path / "exported",
        )
