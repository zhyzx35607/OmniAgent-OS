import json

import pytest

from omniagent.run_replay.runner import create_run, resume_human_input, show_run


def _write_workflow(tmp_path, tasks, workflow_id="human-input-workflow"):
    workflow = tmp_path / f"{workflow_id}.json"
    workflow.write_text(
        json.dumps({"schema_version": 1, "id": workflow_id, "tasks": tasks}),
        encoding="utf-8",
    )
    return workflow


def _paths(tmp_path):
    return {"runs": tmp_path / "runs", "artifacts": tmp_path / "artifacts"}


def test_human_input_waiting_state_resumes_and_persists_submission(tmp_path):
    paths = _paths(tmp_path)
    workflow = _write_workflow(tmp_path, [
        {"id": "draft", "payload": {"operation": "copy", "input": "本周完成用户访谈。"}},
        {
            "id": "human_input",
            "depends_on": ["draft"],
            "payload": {
                "type": "human_input",
                "prompt": "请补充本周进展。",
                "default_from_previous": True,
            },
        },
        {
            "id": "final",
            "depends_on": ["human_input"],
            "payload": {"operation": "append", "suffix": "（已确认）"},
        },
    ])

    created = create_run(workflow, **paths)
    pending = show_run(created["run_id"], **paths)
    record_path = paths["runs"] / f"{created['run_id']}.json"
    pending_record = json.loads(record_path.read_text(encoding="utf-8"))

    assert created["status"] == "awaiting_input"
    assert [step["status"] for step in pending["steps"]] == [
        "succeeded",
        "awaiting_input",
        "pending",
    ]
    assert pending["human_input"] == {
        "step_id": "human_input",
        "prompt": "请补充本周进展。",
        "status": "pending",
        "default_text": "本周完成用户访谈。",
        "default_value": "本周完成用户访谈。",
    }
    initial_events = pending_record["outcomes"]["events"]
    original_draft_artifact = pending_record["steps"]["draft"]["output_ref"]

    submitted_text = "本周完成用户访谈，并整理出三个主要需求。"
    resumed = resume_human_input(created["run_id"], submitted_text, **paths)
    resumed_record = json.loads(record_path.read_text(encoding="utf-8"))

    assert resumed["status"] == "succeeded"
    assert [step["status"] for step in resumed["steps"]] == [
        "succeeded",
        "succeeded",
        "succeeded",
    ]
    assert resumed["steps"][0]["output"] == "本周完成用户访谈。"
    assert resumed["steps"][1]["output"] == submitted_text
    assert resumed["steps"][2]["output"] == f"{submitted_text}（已确认）"
    assert resumed["human_input"] == {
        "step_id": "human_input",
        "prompt": "请补充本周进展。",
        "status": "submitted",
        "value": submitted_text,
        "text": submitted_text,
    }
    assert resumed_record["steps"]["draft"]["output_ref"] == original_draft_artifact
    assert resumed_record["outcomes"]["events"][:len(initial_events)] == initial_events
    assert resumed["human_inputs"] == [{
        "step_id": "human_input",
        "text": submitted_text,
        "created_at": resumed["human_inputs"][0]["created_at"],
    }]

    with pytest.raises(ValueError, match="not awaiting human input"):
        resume_human_input(created["run_id"], "重复提交", **paths)


def test_conditional_human_input_resume_preserves_branch_history(tmp_path):
    paths = _paths(tmp_path)
    workflow = _write_workflow(
        tmp_path,
        [
            {"id": "source", "payload": {"operation": "copy", "input": "ready"}},
            {
                "id": "human_input",
                "depends_on": ["source"],
                "payload": {
                    "type": "human_input",
                    "prompt": "请补充说明。",
                    "condition": {"task": "source", "state": "succeeded"},
                },
            },
            {
                "id": "fallback",
                "depends_on": ["source"],
                "payload": {
                    "operation": "copy",
                    "input": "failure path",
                    "condition": {"task": "source", "state": "failed"},
                },
            },
            {
                "id": "finish",
                "depends_on": ["human_input"],
                "payload": {"operation": "append", "suffix": " done"},
            },
        ],
        workflow_id="conditional-human-input-workflow",
    )

    created = create_run(workflow, **paths)
    pending = show_run(created["run_id"], **paths)
    resumed = resume_human_input(created["run_id"], "user response", **paths)

    assert created["status"] == "awaiting_input"
    assert pending["condition_results"] == [
        {
            "step_id": "fallback",
            "task_id": "source",
            "expected_state": "failed",
            "actual_state": "succeeded",
            "matched": False,
        },
        {
            "step_id": "human_input",
            "task_id": "source",
            "expected_state": "succeeded",
            "actual_state": "succeeded",
            "matched": True,
        },
    ]
    assert pending["selected_branch_task_ids"] == ["human_input"]
    assert resumed["status"] == "succeeded"
    assert resumed["condition_results"] == pending["condition_results"]
    assert resumed["selected_branch_task_ids"] == ["human_input"]
    assert [step["step_id"] for step in resumed["steps"]] == [
        "source",
        "human_input",
        "finish",
    ]
    assert resumed["steps"][-1]["output"] == "user response done"
