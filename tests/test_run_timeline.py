import json

from omniagent.execution_engine import TaskState
from omniagent.run_replay.runner import (
    _append_execution_timeline,
    _ExecutionTimelineRecorder,
    _write_record,
    create_run,
    resume_run,
    run_timeline,
    show_run,
)
from omniagent.run_reports import render_run_report


def test_timeline_recorder_keeps_each_retry_attempt_and_final_state():
    recorder = _ExecutionTimelineRecorder()

    recorder.observe({
        "type": "transition",
        "task_id": "fetch",
        "state": TaskState.RUNNING.value,
        "attempt": 1,
    })
    recorder.observe({
        "type": "transition",
        "task_id": "fetch",
        "state": TaskState.READY.value,
        "decision": "retry",
        "attempt": 1,
    })
    recorder.observe({
        "type": "transition",
        "task_id": "fetch",
        "state": TaskState.RUNNING.value,
        "attempt": 2,
    })
    recorder.observe({
        "type": "transition",
        "task_id": "fetch",
        "state": TaskState.SUCCEEDED.value,
        "decision": "completed",
        "attempt": 2,
    })

    assert [entry["step_id"] for entry in recorder.entries] == ["fetch", "fetch"]
    assert [entry["attempt"] for entry in recorder.entries] == [1, 2]
    assert [entry["start_order"] for entry in recorder.entries] == [1, 2]
    assert [entry["status"] for entry in recorder.entries] == ["failed", "succeeded"]
    assert all(entry["duration_ms"] >= 0 for entry in recorder.entries)


def test_append_execution_timeline_continues_order_and_attempt_numbers():
    previous = [{
        "step_id": "fetch",
        "attempt": 2,
        "start_order": 4,
        "status": "failed",
    }]
    current = [
        {"step_id": "fetch", "attempt": 1, "status": "succeeded"},
        {"step_id": "publish", "attempt": 1, "status": "succeeded"},
    ]

    combined = _append_execution_timeline(previous, current)

    assert [(entry["step_id"], entry["start_order"], entry["attempt"])
            for entry in combined] == [
        ("fetch", 4, 2),
        ("fetch", 5, 3),
        ("publish", 6, 1),
    ]
    assert previous == [{
        "step_id": "fetch",
        "attempt": 2,
        "start_order": 4,
        "status": "failed",
    }]


def test_run_timeline_reports_steps_without_recorded_attempts(tmp_path):
    run_id = "0123456789abcdef0123456789abcdef"
    record = {
        "schema_version": 1,
        "run_id": run_id,
        "status": "failed",
        "workflow": {
            "schema_version": 1,
            "id": "legacy-timeline",
            "tasks": [
                {"id": "fetch", "payload": {"operation": "copy", "input": "x"}},
                {
                    "id": "publish",
                    "depends_on": ["fetch"],
                    "payload": {"operation": "copy", "input": "y"},
                },
            ],
        },
        "execution_timeline": [{
            "step_id": "fetch",
            "status": "succeeded",
            "start_order": 1,
            "step_started_at": "2026-12-19T00:00:00+00:00",
            "duration_ms": 1.5,
        }],
        "steps": {
            "fetch": {"status": "succeeded"},
            "publish": {"status": "failed"},
        },
        "outcomes": {"outcomes": []},
    }
    _write_record(tmp_path / f"{run_id}.json", record)

    timeline = run_timeline(run_id, runs=tmp_path)

    assert [step["step_id"] for step in timeline["steps"]] == ["fetch", "publish"]
    assert timeline["steps"][1] == {
        "step_id": "publish",
        "status": "failed",
        "start_order": None,
        "step_started_at": None,
        "duration_ms": None,
    }
    assert timeline["missing_steps"] == ["publish"]


def test_run_timeline_matches_completed_run_and_report(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "completed-timeline",
                "tasks": [
                    {
                        "id": "finish",
                        "depends_on": ["decorate"],
                        "payload": {"operation": "append", "suffix": "!"},
                    },
                    {
                        "id": "decorate",
                        "depends_on": ["source"],
                        "payload": {"operation": "prefix", "prefix": "hello "},
                    },
                    {"id": "source", "payload": {"operation": "copy", "input": "base"}},
                ],
            }
        ),
        encoding="utf-8",
    )

    created = create_run(workflow, runs=runs, artifacts=artifacts)
    details = show_run(created["run_id"], runs=runs, artifacts=artifacts)
    timeline = run_timeline(created["run_id"], runs=runs)
    report = render_run_report(details)
    steps_by_id = {step["step_id"]: step for step in details["steps"]}

    assert created["status"] == details["status"] == timeline["status"] == "succeeded"
    assert [entry["step_id"] for entry in timeline["steps"]] == [
        "source",
        "decorate",
        "finish",
    ]
    assert [entry["start_order"] for entry in timeline["steps"]] == [1, 2, 3]
    assert [entry["status"] for entry in timeline["steps"]] == [
        steps_by_id[step_id]["status"] for step_id in ("source", "decorate", "finish")
    ]
    assert steps_by_id["finish"]["output"] == "hello base!"
    assert "hello base!" in report
    assert "missing_steps" not in timeline


def test_resume_appends_attempts_after_failure_and_preserves_unexecuted_step(
    tmp_path, monkeypatch
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "resume-timeline",
                "tasks": [
                    {"id": "prepare", "payload": {"operation": "copy", "input": "ready"}},
                    {
                        "id": "publish",
                        "depends_on": ["prepare"],
                        "payload": {"operation": "write_file", "filename": "report.txt"},
                    },
                    {
                        "id": "finish",
                        "depends_on": ["publish"],
                        "payload": {"operation": "append", "suffix": " done"},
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
    initial_timeline = run_timeline(initial["run_id"], runs=runs)

    assert initial["status"] == "failed"
    assert [(entry["step_id"], entry["attempt"], entry["status"])
            for entry in initial_timeline["steps"] if "attempt" in entry] == [
        ("prepare", 1, "succeeded"),
        ("publish", 1, "failed"),
    ]
    assert initial_timeline["steps"][-1] == {
        "step_id": "finish",
        "status": "skipped",
        "start_order": None,
        "step_started_at": None,
        "duration_ms": None,
    }
    assert initial_timeline["missing_steps"] == ["finish"]

    blocker.unlink()
    resumed = resume_run(initial["run_id"], runs=runs, artifacts=artifacts)
    timeline = run_timeline(initial["run_id"], runs=runs)
    details = show_run(initial["run_id"], runs=runs, artifacts=artifacts)
    report = render_run_report(details)

    assert resumed["status"] == details["status"] == timeline["status"] == "succeeded"
    assert [(entry["step_id"], entry["start_order"], entry["attempt"], entry["status"])
            for entry in timeline["steps"]] == [
        ("prepare", 1, 1, "succeeded"),
        ("publish", 2, 1, "failed"),
        ("publish", 3, 2, "succeeded"),
        ("finish", 4, 1, "succeeded"),
    ]
    assert "missing_steps" not in timeline
    assert '"filename":"report.txt"' in details["steps"][-1]["output"]
    assert details["steps"][-1]["output"].endswith('} done')
    assert "done" in report
