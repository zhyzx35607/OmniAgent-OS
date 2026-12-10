import json

import pytest

from omniagent.run_replay.runner import create_run
from omniagent.run_to_workflow import RunWorkflowDefinition


def test_successful_run_becomes_editable_dag_with_declared_input(tmp_path):
    workflow = {
        "schema_version": 1,
        "id": "launch-brief",
        "max_concurrency": 2,
        "tasks": [
            {"id": "research", "payload": {"operation": "copy", "input": "June launch"}},
            {
                "id": "draft",
                "depends_on": ["research"],
                "payload": {"operation": "prefix", "prefix": "Launch update: "},
            },
        ],
    }
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(workflow), encoding="utf-8")
    original = create_run(
        workflow_path,
        runs=tmp_path / "runs",
        artifacts=tmp_path / "artifacts",
    )
    record = json.loads((tmp_path / "runs" / f"{original['run_id']}.json").read_text())
    assert record["status"] == "succeeded"

    definition = RunWorkflowDefinition.from_successful_run(
        record,
        name="Launch update",
        input_fields=[{"task_id": "research", "name": "topic", "label": "发布主题"}],
    )

    tasks = {task.task_id: task for task in definition.tasks}
    assert tasks["research"].payload == {"operation": "copy", "input": "June launch"}
    assert tasks["draft"].depends_on == ("research",)
    assert tasks["draft"].payload == {"operation": "prefix", "prefix": "Launch update: "}

    overridden = definition.graph_with_values({"research": "July launch"})
    overridden_tasks = {task.task_id: task for task in overridden.tasks}
    assert overridden_tasks["research"].payload["input"] == "July launch"
    assert overridden_tasks["draft"].payload == tasks["draft"].payload
    assert overridden_tasks["draft"].depends_on == ("research",)

    with pytest.raises(ValueError, match="unconfigured task 'draft'"):
        definition.graph_with_values({"draft": "direct input"})
