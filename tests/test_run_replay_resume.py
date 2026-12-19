import json
import sys

from omniagent.cli import main
from omniagent.run_replay.runner import (
    create_run,
    resume_run,
    retry_failed_run,
    show_run,
)


def test_cli_resumes_failed_steps_in_the_original_run(
    tmp_path, monkeypatch, capsys
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "resume-after-failure",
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

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
        main()
        return json.loads(capsys.readouterr().out)

    blocker = tmp_path / "workflow-output"
    blocker.write_text("temporarily blocks workflow output", encoding="utf-8")
    source = invoke(
        "create",
        "--workflow",
        str(workflow),
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    source_path = runs / f"{source['run_id']}.json"
    source_record = json.loads(source_path.read_text(encoding="utf-8"))
    prepare_ref = source_record["steps"]["prepare"]["output_ref"]
    assert source["status"] == "failed"
    assert source_record["steps"]["prepare"]["status"] == "succeeded"
    assert source_record["steps"]["write_report"]["status"] == "failed"
    assert source_record["steps"]["finish"]["status"] == "skipped"

    blocker.unlink()
    resumed = invoke(
        "resume",
        source["run_id"],
        "--yes",
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    resumed_record = json.loads(source_path.read_text(encoding="utf-8"))
    shown = invoke(
        "show",
        source["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    steps = {step["step_id"]: step for step in shown["steps"]}

    assert resumed["run_id"] == source["run_id"]
    assert resumed["status"] == shown["status"] == resumed_record["status"] == "succeeded"
    assert resumed_record["steps"]["prepare"]["output_ref"] == prepare_ref
    assert [steps[step_id]["status"] for step_id in ("prepare", "write_report", "finish")] == [
        "succeeded",
        "succeeded",
        "succeeded",
    ]
    assert steps["prepare"]["output"] == "Source text"
    report = {
        "content": "Source text",
        "filename": "report.txt",
        "path": str(tmp_path / "workflow-output" / source["run_id"] / "report.txt"),
    }
    assert steps["write_report"]["output"] == report
    assert steps["finish"]["output"] == json.dumps(
        report, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ) + " [complete]"
    assert (tmp_path / "workflow-output" / source["run_id"] / "report.txt").read_text(
        encoding="utf-8"
    ) == "Source text"
    assert shown["linked_runs"] == {
        "source_run_id": None,
        "replay_run_ids": [],
        "retry_run_ids": [],
    }


def test_resume_replaces_branch_selection_when_source_outcome_changes(
    tmp_path, monkeypatch
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "resume-conditional-branch",
                "tasks": [
                    {
                        "id": "failure_branch",
                        "depends_on": ["source"],
                        "payload": {
                            "operation": "copy",
                            "input": "source failed",
                            "condition": {"task": "source", "state": "failed"},
                        },
                    },
                    {
                        "id": "success_branch",
                        "depends_on": ["source"],
                        "payload": {
                            "operation": "copy",
                            "input": "source succeeded",
                            "condition": {"task": "source", "state": "succeeded"},
                        },
                    },
                    {
                        "id": "source",
                        "payload": {
                            "operation": "write_file",
                            "filename": "source.txt",
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    blocker = tmp_path / "workflow-output"
    blocker.write_text("temporarily blocks workflow output", encoding="utf-8")

    initial = create_run(workflow, runs=runs, artifacts=artifacts)
    initial_detail = show_run(initial["run_id"], runs=runs, artifacts=artifacts)
    assert initial["status"] == "failed"
    assert initial_detail["selected_branch_task_ids"] == ["failure_branch"]

    blocker.unlink()
    resumed = resume_run(initial["run_id"], runs=runs, artifacts=artifacts)
    resumed_detail = show_run(initial["run_id"], runs=runs, artifacts=artifacts)

    assert resumed["status"] == "succeeded"
    assert resumed_detail["selected_branch_task_ids"] == ["success_branch"]
    assert {
        row["step_id"]: row["actual_state"]
        for row in resumed_detail["condition_results"]
    } == {"failure_branch": "succeeded", "success_branch": "succeeded"}
    assert [step["step_id"] for step in resumed_detail["steps"]] == [
        "source",
        "success_branch",
    ]


def test_resume_retries_cancelled_steps(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "resume-cancelled-step",
                "tasks": [
                    {"id": "source", "payload": {"operation": "copy", "input": "ready"}},
                    {
                        "id": "finish",
                        "depends_on": ["source"],
                        "payload": {"operation": "append", "suffix": " done"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    initial = create_run(workflow, runs=runs, artifacts=artifacts)
    record_path = runs / f"{initial['run_id']}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["status"] = "cancelled"
    record["steps"]["source"]["status"] = "cancelled"
    record["steps"]["finish"]["status"] = "skipped"
    for outcome in record["outcomes"]["outcomes"]:
        outcome["state"] = "cancelled" if outcome["task_id"] == "source" else "skipped"
    record["outcomes"]["status"] = "cancelled"
    record_path.write_text(json.dumps(record), encoding="utf-8")

    resumed = resume_run(initial["run_id"], runs=runs, artifacts=artifacts)

    assert resumed["status"] == "succeeded"
    assert [step["status"] for step in resumed["steps"]] == ["succeeded", "succeeded"]


def test_retry_failed_run_preserves_source_and_reuses_successful_outputs(
    tmp_path, monkeypatch
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "retry-failed-output",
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

    source = create_run(workflow, runs=runs, artifacts=artifacts)
    source_path = runs / f"{source['run_id']}.json"
    source_bytes = source_path.read_bytes()
    source_record = json.loads(source_bytes)
    prepare_ref = source_record["steps"]["prepare"]["output_ref"]
    assert source["status"] == "failed"

    blocker.unlink()
    retried = retry_failed_run(source["run_id"], runs=runs, artifacts=artifacts)
    retry_record = json.loads(
        (runs / f"{retried['run_id']}.json").read_text(encoding="utf-8")
    )

    assert source_path.read_bytes() == source_bytes
    assert retried["kind"] == "retry"
    assert retried["run_id"] != source["run_id"]
    assert retried["original_run_id"] == retried["source_run_id"] == source["run_id"]
    assert retried["status"] == "succeeded"
    assert retried["reused_steps"] == ["prepare"]
    assert retried["executed_steps"] == ["write_report", "finish"]
    assert retry_record["steps"]["prepare"]["output_ref"] == prepare_ref
    assert set(retry_record["artifact_scopes"]) == {source["run_id"], retried["run_id"]}

    details = show_run(retried["run_id"], runs=runs, artifacts=artifacts)
    steps = {step["step_id"]: step for step in details["steps"]}
    assert steps["prepare"]["output"] == "Source text"
    assert steps["write_report"]["output"]["path"] == str(
        tmp_path / "workflow-output" / retried["run_id"] / "report.txt"
    )
    assert (tmp_path / "workflow-output" / retried["run_id"] / "report.txt").read_text(
        encoding="utf-8"
    ) == "Source text"
    assert show_run(source["run_id"], runs=runs, artifacts=artifacts)["linked_runs"] == {
        "source_run_id": None,
        "replay_run_ids": [],
        "retry_run_ids": [retried["run_id"]],
    }


def test_retry_failed_run_reevaluates_conditional_branches(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "retry-conditional-branch",
                "tasks": [
                    {
                        "id": "failure_branch",
                        "depends_on": ["source"],
                        "payload": {
                            "operation": "copy",
                            "input": "source failed",
                            "condition": {"task": "source", "state": "failed"},
                        },
                    },
                    {
                        "id": "success_branch",
                        "depends_on": ["source"],
                        "payload": {
                            "operation": "copy",
                            "input": "source succeeded",
                            "condition": {"task": "source", "state": "succeeded"},
                        },
                    },
                    {
                        "id": "source",
                        "payload": {
                            "operation": "write_file",
                            "filename": "source.txt",
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    blocker = tmp_path / "workflow-output"
    blocker.write_text("temporarily blocks workflow output", encoding="utf-8")

    source = create_run(workflow, runs=runs, artifacts=artifacts)
    assert source["status"] == "failed"
    blocker.unlink()

    retried = retry_failed_run(source["run_id"], runs=runs, artifacts=artifacts)
    details = show_run(retried["run_id"], runs=runs, artifacts=artifacts)

    assert retried["status"] == "succeeded"
    assert retried["selected_branch_task_ids"] == ["success_branch"]
    assert {
        row["step_id"]: row["actual_state"] for row in details["condition_results"]
    } == {"failure_branch": "succeeded", "success_branch": "succeeded"}
    assert [step["step_id"] for step in details["steps"]] == [
        "source",
        "success_branch",
    ]
