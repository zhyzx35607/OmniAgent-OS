import json

from omniagent.run_comparison import RunComparisonStore
from omniagent.run_replay import create_run


def test_compares_two_executed_workflows_and_aligns_unmatched_steps(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    before_workflow = tmp_path / "before.json"
    after_workflow = tmp_path / "after.json"
    before_workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "before",
                "tasks": [
                    {"id": "research", "payload": {"operation": "copy", "input": "May"}},
                    {
                        "id": "draft",
                        "depends_on": ["research"],
                        "payload": {"operation": "prefix", "prefix": "Draft: "},
                    },
                    {
                        "id": "publish",
                        "depends_on": ["draft"],
                        "payload": {"operation": "append", "suffix": " [ready]"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    after_workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "after",
                "tasks": [
                    {"id": "research", "payload": {"operation": "copy", "input": "June"}},
                    {
                        "id": "draft",
                        "depends_on": ["research"],
                        "payload": {"operation": "prefix", "prefix": "Review: "},
                    },
                    {
                        "id": "review",
                        "depends_on": ["draft"],
                        "payload": {"operation": "append", "suffix": " [checked]"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    before = create_run(before_workflow, runs=runs, artifacts=artifacts)
    after = create_run(after_workflow, runs=runs, artifacts=artifacts)
    store = RunComparisonStore(runs, artifacts)

    assert {run["run_id"] for run in store.list_runs()} == {
        before["run_id"],
        after["run_id"],
    }
    comparison = store.compare(before["run_id"], after["run_id"])
    steps = {step["step_id"]: step for step in comparison["steps"]}

    assert steps["research"]["change"] == "changed"
    assert {"input", "output"} <= set(steps["research"]["differences"])
    assert steps["research"]["left"]["input"]["payload"]["input"] == "May"
    assert steps["research"]["right"]["input"]["payload"]["input"] == "June"
    assert steps["publish"]["change"] == "removed"
    assert steps["publish"]["right"] is None
    assert steps["review"]["change"] == "added"
    assert steps["review"]["left"] is None
    assert steps["review"]["right"]["output"] == "Review: June [checked]"
