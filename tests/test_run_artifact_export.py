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


def test_export_run_artifacts_copies_existing_recorded_source_and_explanation(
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
    assert artifact["size_bytes"] == len(content.encode("utf-8"))
    artifact_path = Path(artifact["path"])
    assert artifact_path.resolve() == (output_directory / filename).resolve()
    assert artifact_path.read_text(encoding="utf-8") == content
    assert original_file.read_text(encoding="utf-8") == content

    explanation_name = "运行产物说明.md"
    assert set(result["files"]) == {filename, explanation_name}
    explanation = (output_directory / explanation_name).read_text(encoding="utf-8")
    assert filename in explanation
    assert run["run_id"] in explanation
    assert (
        f"- `{filename}`（步骤 `write_report`），{len(content.encode('utf-8'))} 字节，"
        f"位置：`{artifact_path}`"
    ) in explanation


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


def test_export_run_artifacts_does_not_overwrite_existing_destination(
    tmp_path, monkeypatch
):
    run, runs, artifacts = _create_run(
        tmp_path,
        monkeypatch,
        [{
            "id": "write_report",
            "payload": {
                "operation": "write_file",
                "filename": "report.txt",
                "input": "New report contents",
            },
        }],
    )
    output_directory = tmp_path / "exported"
    output_directory.mkdir()
    existing_file = output_directory / "report.txt"
    existing_file.write_text("Keep this file", encoding="utf-8")

    result = export_run_artifacts(
        run["run_id"],
        runs=runs,
        artifacts=artifacts,
        output_directory=output_directory,
    )

    assert existing_file.read_text(encoding="utf-8") == "Keep this file"
    assert result["artifact_count"] == 0
    assert result["artifacts"] == []
    assert result["skipped_conflicts"] == [{
        "task_id": "write_report",
        "filename": "report.txt",
        "path": str(existing_file),
    }]
    explanation = (output_directory / "运行产物说明.md").read_text(encoding="utf-8")
    assert "同名文件未覆盖" in explanation
    assert "report.txt" in explanation


def test_export_run_artifacts_reports_and_skips_missing_source(
    tmp_path, monkeypatch
):
    run, runs, artifacts = _create_run(
        tmp_path,
        monkeypatch,
        [{
            "id": "write_report",
            "payload": {
                "operation": "write_file",
                "filename": "report.txt",
                "input": "Generated report contents",
            },
        }],
    )
    source = tmp_path / "workflow-output" / run["run_id"] / "report.txt"
    assert source.is_file()
    source.unlink()
    output_directory = tmp_path / "exported"

    result = export_run_artifacts(
        run["run_id"],
        runs=runs,
        artifacts=artifacts,
        output_directory=output_directory,
    )

    assert result["artifact_count"] == 0
    assert result["artifacts"] == []
    assert result["missing_artifacts"] == [{
        "task_id": "write_report",
        "filename": "report.txt",
        "path": str(source),
    }]
    assert not (output_directory / "report.txt").exists()
    explanation = (output_directory / "运行产物说明.md").read_text(encoding="utf-8")
    assert "源产物不可用" in explanation
    assert str(source) in explanation


def test_export_run_artifacts_does_not_overwrite_existing_explanation(
    tmp_path, monkeypatch
):
    run, runs, artifacts = _create_run(
        tmp_path,
        monkeypatch,
        [{
            "id": "write_report",
            "payload": {
                "operation": "write_file",
                "filename": "report.txt",
                "input": "Generated report contents",
            },
        }],
    )
    output_directory = tmp_path / "exported"
    output_directory.mkdir()
    explanation_name = "运行产物说明.md"
    existing_explanation = output_directory / explanation_name
    existing_explanation.write_text("Keep this explanation", encoding="utf-8")

    result = export_run_artifacts(
        run["run_id"],
        runs=runs,
        artifacts=artifacts,
        output_directory=output_directory,
    )

    assert existing_explanation.read_text(encoding="utf-8") == "Keep this explanation"
    explanation_files = [
        name for name in result["files"] if name.startswith("运行产物说明")
    ]
    assert len(explanation_files) == 1
    assert explanation_files[0] != explanation_name
    generated_explanation = output_directory / explanation_files[0]
    assert generated_explanation.is_file()
    assert run["run_id"] in generated_explanation.read_text(encoding="utf-8")
    assert explanation_files == ["运行产物说明 (2).md"]
    generated_bytes = generated_explanation.read_bytes()
    repeated = export_run_artifacts(
        run["run_id"],
        runs=runs,
        artifacts=artifacts,
        output_directory=output_directory,
    )
    assert repeated["files"] == ["运行产物说明 (3).md"]
    assert existing_explanation.read_text(encoding="utf-8") == "Keep this explanation"
    assert generated_explanation.read_bytes() == generated_bytes


def test_export_run_artifacts_reports_missing_run_record_and_skips_export(tmp_path):
    run_id = "f" * 32
    output_directory = tmp_path / "exported"
    with pytest.raises(ValueError, match="was not found"):
        export_run_artifacts(
            run_id,
            runs=tmp_path / "runs",
            artifacts=tmp_path / "artifacts",
            output_directory=output_directory,
        )
    assert not output_directory.exists()
