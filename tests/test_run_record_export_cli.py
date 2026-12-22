import json
import sys

import pytest

from omniagent.cli import main
from omniagent.run_replay.runner import create_run


def _create_export_run(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "omniagent-artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "export-workflow",
                "tasks": [
                    {
                        "id": "publish",
                        "payload": {
                            "operation": "copy",
                            "input": "Exported workflow output",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    created = create_run(workflow, runs=runs, artifacts=artifacts)
    return created, runs


def test_cli_export_writes_saved_run_record_as_json(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    created, runs = _create_export_run(tmp_path)
    record_path = runs / f"{created['run_id']}.json"
    output_path = tmp_path / "run.json"
    original_record = record_path.read_bytes()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "omniagent",
            "run-replay",
            "export",
            created["run_id"],
            "--runs",
            str(runs),
            "--format",
            "json",
            "--output",
            str(output_path),
        ],
    )

    main()

    exported = json.loads(output_path.read_text(encoding="utf-8"))
    assert exported["run_id"] == created["run_id"]
    assert exported["status"] == "succeeded"
    assert exported["steps"][0]["step_id"] == "publish"
    assert exported["steps"][0]["output"] == "Exported workflow output"
    assert isinstance(exported["steps"][0]["duration_ms"], (int, float))
    assert record_path.read_bytes() == original_record
    capsys.readouterr()


def test_cli_export_writes_markdown_with_run_and_output(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    created, runs = _create_export_run(tmp_path)
    output_path = tmp_path / "run.md"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "omniagent",
            "run-replay",
            "export",
            created["run_id"],
            "--runs",
            str(runs),
            "--format",
            "markdown",
            "--output",
            str(output_path),
        ],
    )

    main()

    report = output_path.read_text(encoding="utf-8")
    assert created["run_id"] in report
    assert "Exported workflow output" in report
    capsys.readouterr()


def test_cli_export_writes_timeline_markdown_without_changing_run_record(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    created, runs = _create_export_run(tmp_path)
    record_path = runs / f"{created['run_id']}.json"
    output_path = tmp_path / "timeline.md"
    original_record = record_path.read_bytes()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "omniagent",
            "run-replay",
            "export",
            created["run_id"],
            "--runs",
            str(runs),
            "--format",
            "timeline-markdown",
            "--output",
            str(output_path),
        ],
    )

    main()

    report = output_path.read_text(encoding="utf-8")
    assert report.startswith("# 运行时间线审阅报告")
    assert created["run_id"] in report
    assert "| 1 | publish | 1 | 成功（succeeded）" in report
    assert record_path.read_bytes() == original_record
    capsys.readouterr()


def test_cli_export_reports_missing_run_id(tmp_path, monkeypatch, capsys):
    missing_run_id = "f" * 32
    output_path = tmp_path / "missing.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "omniagent",
            "run-replay",
            "export",
            missing_run_id,
            "--runs",
            str(tmp_path / "runs"),
            "--format",
            "json",
            "--output",
            str(output_path),
        ],
    )

    with pytest.raises(SystemExit) as error:
        main()

    assert error.value.code != 0
    message = json.loads(capsys.readouterr().err)["error"]
    assert "未找到运行记录" in message
    assert f"omniagent run-replay history --runs {tmp_path}/runs" in message
    assert f"omniagent run-replay export {missing_run_id}" in message
    assert not output_path.exists()


def test_cli_export_refuses_to_overwrite_source_record(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    created, runs = _create_export_run(tmp_path)
    record_path = runs / f"{created['run_id']}.json"
    original_record = record_path.read_bytes()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "omniagent",
            "run-replay",
            "export",
            created["run_id"],
            "--runs",
            str(runs),
            "--format",
            "markdown",
            "--output",
            str(record_path),
        ],
    )

    with pytest.raises(SystemExit) as error:
        main()

    assert error.value.code != 0
    assert "导出目标不能覆盖原运行记录" in capsys.readouterr().err
    assert record_path.read_bytes() == original_record
