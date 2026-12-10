import json

from omniagent.artifact_store import ArtifactRef, FileArtifactStore
from omniagent.run_replay.runner import create_run
from omniagent.run_to_workflow import (
    RunWorkflowDefinition,
    RunWorkflowStore,
    create_run_from_workflow,
)
from omniagent.workflow_template_library import WorkflowTemplate, WorkflowTemplateStore


def test_template_round_trip_creates_and_runs_an_independent_workflow(tmp_path):
    source = {
        "schema_version": 1,
        "id": "source",
        "tasks": [
            {"id": "input", "payload": {"operation": "copy", "input": "原始输入"}},
            {
                "id": "summary",
                "depends_on": ["input"],
                "payload": {"operation": "prefix", "prefix": "摘要："},
            },
        ],
    }
    source_path = tmp_path / "source.json"
    source_path.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
    original = create_run(source_path, runs=tmp_path / "runs", artifacts=tmp_path / "artifacts")
    record = json.loads(
        (tmp_path / "runs" / f"{original['run_id']}.json").read_text(encoding="utf-8")
    )
    workflow = RunWorkflowDefinition.from_successful_run(
        record,
        name="原工作流",
        input_fields=[{"task_id": "input", "name": "topic", "label": "主题"}],
    )

    templates = WorkflowTemplateStore(tmp_path / "templates")
    template = WorkflowTemplate.create(
        workflow,
        name="发布摘要",
        description="生成发布主题摘要",
        tags=["发布", "摘要"],
        default_inputs={"input": "模板默认主题"},
    )
    templates.save(template)
    export_path = templates.export_file(template.id, tmp_path / "分享.json")
    imported_store = WorkflowTemplateStore(tmp_path / "imported")
    imported = imported_store.import_file(export_path)
    assert imported.to_dict() == template.to_dict()
    assert imported.step_count == 2
    collision_copy = imported_store.import_file(export_path)
    assert collision_copy.id != imported.id

    definitions = RunWorkflowStore(tmp_path / "workflow-definitions")
    copy = templates.create_workflow(template.id, definitions)
    assert copy.id != workflow.id
    assert copy.name == "发布摘要 副本"
    assert definitions.get(copy.id).tasks[0].payload["input"] == "模板默认主题"

    run = create_run_from_workflow(
        copy,
        runs=tmp_path / "copy-runs",
        artifacts=tmp_path / "copy-artifacts",
    )
    assert run["status"] == "succeeded"
    run_record = json.loads(
        (tmp_path / "copy-runs" / f"{run['run_id']}.json").read_text(encoding="utf-8")
    )
    output_ref = ArtifactRef.from_dict(run_record["steps"]["summary"]["output_ref"])
    output = b"".join(
        FileArtifactStore(tmp_path / "copy-artifacts").open(
            output_ref, authorized_runs=[run["run_id"]]
        )
    )
    assert json.loads(output) == "摘要：模板默认主题"
