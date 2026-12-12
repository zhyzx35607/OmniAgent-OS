import time

from omniagent.run_to_workflow import RunWorkflowDefinition
from omniagent.run_to_workflow.service import RunWorkflowService


def test_human_input_waits_persists_and_resumes_with_submitted_text(tmp_path):
    draft = "初稿：本周完成用户访谈。"
    submitted_text = "最终正文：已完成用户访谈，并确认交付范围。"
    definition = RunWorkflowDefinition.from_dict({
        "schema_version": 1,
        "id": "human-input-resume",
        "name": "人工修改初稿",
        "description": "修改初稿后写入最终文件。",
        "source_run_id": "human-input-test",
        "max_concurrency": 1,
        "tasks": [
            {"id": "draft", "payload": {"operation": "copy", "input": draft}},
            {
                "id": "human_input",
                "depends_on": ["draft"],
                "payload": {
                    "type": "human_input",
                    "prompt": "请检查并修改正文。",
                    "default_from_previous": True,
                },
            },
            {
                "id": "final_file",
                "depends_on": ["human_input"],
                "payload": {"operation": "write_file", "filename": "最终稿.md"},
            },
        ],
    })
    service = RunWorkflowService(tmp_path)
    service.definitions.save(definition)
    started = service.start(definition.id, {})
    run_id = started["run_id"]

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        waiting = service.detail(run_id)
        if waiting.get("status") in {"awaiting_input", "failed"}:
            break
        time.sleep(0.01)

    states = {step["step_id"]: step["status"] for step in waiting["steps"]}
    assert waiting["status"] == "awaiting_input"
    assert states == {
        "draft": "succeeded",
        "human_input": "awaiting_input",
        "final_file": "pending",
    }
    assert waiting["human_input"]["default_text"] == draft
    assert not (tmp_path / "workflow-output" / run_id / "最终稿.md").exists()

    restored_service = RunWorkflowService(tmp_path)
    restored = restored_service.detail(run_id)
    assert restored["status"] == "awaiting_input"
    assert restored["human_input"]["default_text"] == draft
    assert any(
        run["run_id"] == run_id and run["status"] == "awaiting_input"
        for run in restored_service.list_runs()
    )

    completed = restored_service.submit_human_input(run_id, submitted_text)
    completed_steps = {step["step_id"]: step for step in completed["steps"]}
    assert completed["status"] == "succeeded"
    assert completed_steps["human_input"]["output"] == submitted_text
    assert completed_steps["final_file"]["output"]["content"] == submitted_text
    assert completed["human_input"]["value"] == submitted_text
    output_path = tmp_path / "workflow-output" / run_id / "最终稿.md"
    assert output_path.read_text(encoding="utf-8") == submitted_text
