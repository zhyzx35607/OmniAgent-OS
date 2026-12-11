import json

from omniagent.run_replay.runner import create_run, decide_approval, show_run


def test_approval_pauses_records_comments_and_resumes_downstream_steps(tmp_path):
    workflow = tmp_path / "approval.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "approval-test",
                "tasks": [
                    {"id": "prepare", "payload": {"operation": "copy", "input": "Review this"}},
                    {
                        "id": "review",
                        "depends_on": ["prepare"],
                        "payload": {"type": "approval", "prompt": "Confirm this result"},
                    },
                    {
                        "id": "continue",
                        "depends_on": ["review"],
                        "payload": {"operation": "append", "suffix": " approved"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    paths = {"runs": tmp_path / "runs", "artifacts": tmp_path / "artifacts"}

    created = create_run(workflow, **paths)
    pending = show_run(created["run_id"], **paths)
    assert pending["status"] == "awaiting_approval"
    assert pending["approval"]["prompt"] == "Confirm this result"
    assert pending["approval"]["result"] == "Review this"
    assert [step["status"] for step in pending["steps"]] == [
        "succeeded",
        "awaiting_approval",
        "pending",
    ]

    noted = decide_approval(created["run_id"], "comment", "Looks correct", **paths)
    assert noted["status"] == "awaiting_approval"
    assert noted["approval"]["comments"][0]["comment"] == "Looks correct"

    resumed = decide_approval(created["run_id"], "approve", "Proceed", **paths)
    assert resumed["status"] == "succeeded"
    assert resumed["steps"][2]["output"] == "Review this approved"
    assert resumed["approval"]["status"] == "approved"
    assert [step["step_id"] for step in resumed["steps"] if step["status"] == "succeeded"] == [
        "prepare",
        "review",
        "continue",
    ]


def test_rejecting_approval_ends_run_without_running_downstream_steps(tmp_path):
    workflow = tmp_path / "approval.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "approval-rejection-test",
                "tasks": [
                    {"id": "review", "payload": {"type": "approval", "prompt": "Confirm?"}},
                    {
                        "id": "continue",
                        "depends_on": ["review"],
                        "payload": {"operation": "copy", "input": "must not run"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    paths = {"runs": tmp_path / "runs", "artifacts": tmp_path / "artifacts"}

    created = create_run(workflow, **paths)
    rejected = decide_approval(created["run_id"], "reject", "Needs changes", **paths)

    assert rejected["status"] == "rejected"
    assert rejected["approval"]["status"] == "rejected"
    assert rejected["approval"]["comments"][0]["comment"] == "Needs changes"
    assert [step["status"] for step in rejected["steps"]] == ["rejected", "pending"]
