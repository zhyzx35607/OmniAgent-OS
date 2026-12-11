import json

import pytest

from omniagent.run_replay.runner import create_run, show_run
from omniagent.run_to_workflow import (
    RunWorkflowDefinition,
    RunWorkflowStore,
    create_run_from_workflow,
)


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


def test_saved_workflow_form_values_run_and_remain_in_the_run_record(tmp_path):
    source = {
        "schema_version": 1,
        "id": "source",
        "tasks": [
            {"id": "research", "payload": {"operation": "copy", "input": "旧主题"}},
            {
                "id": "draft",
                "depends_on": ["research"],
                "payload": {"operation": "prefix", "prefix": "发布摘要："},
            },
        ],
    }
    source_path = tmp_path / "source.json"
    source_path.write_text(json.dumps(source), encoding="utf-8")
    original = create_run(
        source_path, runs=tmp_path / "source-runs", artifacts=tmp_path / "source-artifacts"
    )
    source_record = json.loads(
        (tmp_path / "source-runs" / f"{original['run_id']}.json").read_text(encoding="utf-8")
    )

    definition = RunWorkflowDefinition.from_successful_run(
        source_record,
        workflow_id="publish-summary",
        name="发布摘要",
        input_fields=[{
            "task_id": "research",
            "name": "topic",
            "label": "发布主题",
            "description": "填写本次发布主题。",
            "kind": "text",
            "required": True,
        }],
    )
    definitions = RunWorkflowStore(tmp_path / "workflow-definitions")
    definitions.save(definition)
    reopened = definitions.get(definition.id)

    run = create_run_from_workflow(
        reopened,
        runs=tmp_path / "runs",
        artifacts=tmp_path / "artifacts",
        values={"research": "夏季上新"},
    )

    record = json.loads((tmp_path / "runs" / f"{run['run_id']}.json").read_text(encoding="utf-8"))
    detail = show_run(run["run_id"], runs=tmp_path / "runs", artifacts=tmp_path / "artifacts")
    assert run["status"] == "succeeded"
    assert record["input_overrides"] == {"research": "夏季上新"}
    assert detail["steps"][0]["input"]["payload"]["input"] == "夏季上新"
    assert detail["steps"][1]["output"] == "发布摘要：夏季上新"


def test_successful_run_can_become_workflow_when_unselected_branch_has_no_artifact(tmp_path):
    source = {
        "schema_version": 1,
        "id": "conditional-source",
        "tasks": [
            {"id": "source", "payload": {"operation": "copy", "input": "完成"}},
            {
                "id": "summary",
                "depends_on": ["source"],
                "payload": {
                    "operation": "prefix",
                    "prefix": "摘要：",
                    "condition": {"task": "source", "state": "succeeded"},
                },
            },
            {
                "id": "diagnosis",
                "depends_on": ["source"],
                "payload": {
                    "operation": "prefix",
                    "prefix": "诊断：",
                    "condition": {"task": "source", "state": "failed"},
                },
            },
        ],
    }
    workflow_path = tmp_path / "conditional.json"
    workflow_path.write_text(json.dumps(source), encoding="utf-8")
    run = create_run(
        workflow_path,
        runs=tmp_path / "runs",
        artifacts=tmp_path / "artifacts",
    )
    record = json.loads((tmp_path / "runs" / f"{run['run_id']}.json").read_text())

    definition = RunWorkflowDefinition.from_successful_run(record, name="条件工作流")

    assert [task.task_id for task in definition.tasks] == ["source", "summary", "diagnosis"]
    assert definition.tasks[2].payload["condition"] == {"task": "source", "state": "failed"}
