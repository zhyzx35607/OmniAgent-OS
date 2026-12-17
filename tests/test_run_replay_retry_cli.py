from __future__ import annotations

import io
import json
import re
import sys

from omniagent.cli import main
from omniagent.run_replay.runner import create_run


def _create_failed_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "retry-cli-confirmation",
                "tasks": [
                    {
                        "id": "prepare",
                        "payload": {
                            "operation": "copy",
                            "input": "input preserved in the original record",
                        },
                    },
                    {
                        "id": "publish",
                        "depends_on": ["prepare"],
                        "payload": {
                            "operation": "write_file",
                            "filename": "report.txt",
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    output_blocker = tmp_path / "workflow-output"
    output_blocker.write_text("temporarily blocks workflow output", encoding="utf-8")
    source = create_run(workflow, runs=runs, artifacts=artifacts)
    source_path = runs / f"{source['run_id']}.json"
    source_bytes = source_path.read_bytes()
    source_record = json.loads(source_bytes)
    assert source["status"] == "failed"
    assert source_record["workflow"]["tasks"][0]["payload"]["input"] == (
        "input preserved in the original record"
    )

    output_blocker.unlink()
    return source, source_path, source_bytes, runs, artifacts


def _invoke(monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
    main()


def test_retry_failed_cli_defaults_confirmation_to_no(
    tmp_path, monkeypatch, capsys
):
    source, source_path, source_bytes, runs, artifacts = _create_failed_run(
        tmp_path, monkeypatch
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n"))

    _invoke(
        monkeypatch,
        "retry-failed",
        source["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )

    capsys.readouterr()
    assert source_path.read_bytes() == source_bytes
    assert list(runs.glob("*.json")) == [source_path]


def test_retry_failed_cli_yes_creates_viewable_linked_result(
    tmp_path, monkeypatch, capsys
):
    source, source_path, source_bytes, runs, artifacts = _create_failed_run(
        tmp_path, monkeypatch
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    _invoke(
        monkeypatch,
        "retry-failed",
        source["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
        "--yes",
    )

    retry_output = capsys.readouterr().out
    retry_id_match = re.search(r"新运行 ID：([a-f0-9]{32})", retry_output)
    assert retry_id_match is not None, retry_output
    retry_id = retry_id_match.group(1)
    retry_path = runs / f"{retry_id}.json"
    retry_record = json.loads(retry_path.read_text(encoding="utf-8"))
    assert source_path.read_bytes() == source_bytes
    assert retry_id != source["run_id"]
    assert retry_record["kind"] == "retry"
    assert retry_record["source_run_id"] == source["run_id"]
    assert retry_record["workflow"]["tasks"][0]["payload"]["input"] == (
        "input preserved in the original record"
    )
    assert "新运行状态：成功（succeeded）" in retry_output
    assert "  - prepare：成功（succeeded）" in retry_output
    assert '    结果："input preserved in the original record"' in retry_output
    report = tmp_path / "workflow-output" / retry_id / "report.txt"
    assert "  - publish：成功（succeeded）" in retry_output
    assert f'"path": "{report}"' in retry_output

    _invoke(
        monkeypatch,
        "show",
        retry_id,
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    details = json.loads(capsys.readouterr().out)
    steps = {step["step_id"]: step for step in details["steps"]}
    assert details["linked_runs"]["source_run_id"] == source["run_id"]
    assert steps["prepare"]["output"] == "input preserved in the original record"
    report = tmp_path / "workflow-output" / retry_id / "report.txt"
    assert steps["publish"]["output"]["path"] == str(report)
    assert report.read_text(encoding="utf-8") == "input preserved in the original record"


def test_retry_failed_cli_json_includes_retry_summary_and_step_results(
    tmp_path, monkeypatch, capsys
):
    source, _, _, runs, artifacts = _create_failed_run(tmp_path, monkeypatch)

    _invoke(
        monkeypatch,
        "retry-failed",
        source["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
        "--yes",
        "--format",
        "json",
    )

    result = json.loads(capsys.readouterr().out)
    steps = {step["step_id"]: step for step in result["steps"]}
    assert result["original_run_id"] == source["run_id"]
    assert result["retry_run_id"] == result["run_id"]
    assert result["executed_steps"] == ["publish"]
    assert result["reused_steps"] == ["prepare"]
    assert steps["prepare"]["status"] == "succeeded"
    assert steps["prepare"]["output"] == "input preserved in the original record"
    assert steps["publish"]["status"] == "succeeded"
    assert steps["publish"]["output"]["path"].endswith("report.txt")
