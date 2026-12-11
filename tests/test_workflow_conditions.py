import json

import pytest

from omniagent.run_replay.runner import show_run
from omniagent.run_to_workflow import RunWorkflowDefinition, create_run_from_workflow


@pytest.mark.parametrize(
    ("fail_source", "expected_status", "selected_step", "unselected_step"),
    [
        (False, "succeeded", "summary", "diagnosis"),
        (True, "failed", "diagnosis", "summary"),
    ],
    ids=["成功分支", "失败分支"],
)
def test_workflow_runs_only_the_branch_matching_source_result(
    tmp_path, fail_source, expected_status, selected_step, unselected_step
):
    source = {"id": "source", "payload": {"operation": "copy", "input": "发布内容"}}
    if fail_source:
        source["required_capabilities"] = ["unavailable-capability"]
    definition = RunWorkflowDefinition.from_dict({
        "schema_version": 1,
        "id": "conditional-workflow",
        "name": "条件分支验证",
        "source_run_id": "source-run",
        "tasks": [
            source,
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
                "id": "summary-finish",
                "depends_on": ["summary"],
                "payload": {"operation": "append", "suffix": "（已完成）"},
            },
            {
                "id": "diagnosis",
                "depends_on": ["source"],
                "payload": {
                    "operation": "copy",
                    "input": "已生成失败诊断",
                    "condition": {"task": "source", "state": "failed"},
                },
            },
            {
                "id": "diagnosis-finish",
                "depends_on": ["diagnosis"],
                "payload": {"operation": "append", "suffix": "（已完成）"},
            },
        ],
    })

    run = create_run_from_workflow(
        definition,
        runs=tmp_path / "runs",
        artifacts=tmp_path / "artifacts",
    )
    run_record = json.loads(
        (tmp_path / "runs" / f"{run['run_id']}.json").read_text(encoding="utf-8")
    )
    detail = show_run(run["run_id"], runs=tmp_path / "runs", artifacts=tmp_path / "artifacts")

    assert run["status"] == expected_status
    selected_finish = f"{selected_step}-finish"
    unselected_finish = f"{unselected_step}-finish"
    assert run["executed_steps"] == ["source", selected_step, selected_finish]
    assert selected_step in run_record["steps"]
    assert selected_finish in run_record["steps"]
    assert unselected_step not in run_record["steps"]
    assert unselected_finish not in run_record["steps"]
    assert [step["step_id"] for step in detail["steps"]] == [
        "source", selected_step, selected_finish
    ]
    assert detail["selected_branch_task_ids"] == [selected_step]
    condition_results = {row["step_id"]: row for row in detail["condition_results"]}
    assert condition_results == {
        "summary": {
            "step_id": "summary",
            "task_id": "source",
            "expected_state": "succeeded",
            "actual_state": "failed" if fail_source else "succeeded",
            "matched": not fail_source,
        },
        "diagnosis": {
            "step_id": "diagnosis",
            "task_id": "source",
            "expected_state": "failed",
            "actual_state": "failed" if fail_source else "succeeded",
            "matched": fail_source,
        },
    }
    expected_output = (
        "已生成失败诊断（已完成）" if fail_source else "摘要：发布内容（已完成）"
    )
    assert detail["steps"][-1]["output"] == expected_output
