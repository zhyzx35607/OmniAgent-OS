import json

from omniagent.run_comparison import RunComparisonStore
from omniagent.run_replay import create_run
from omniagent.run_replay.cli import main as run_replay_main


def test_compares_two_executed_workflows_and_aligns_unmatched_steps(tmp_path, capsys):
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
    assert comparison["parameters"]["left"]["research"]["input"] == "May"
    assert comparison["parameters"]["right"]["research"]["input"] == "June"
    assert comparison["parameters"]["differences"] == [
        {
            "step_id": "research",
            "field": "input",
            "name": "research · input",
            "change": "changed",
            "left": "May",
            "right": "June",
        },
        {
            "step_id": "draft",
            "field": "prefix",
            "name": "draft · prefix",
            "change": "changed",
            "left": "Draft: ",
            "right": "Review: ",
        },
        {
            "step_id": "publish",
            "field": "operation",
            "name": "publish · operation",
            "change": "removed",
            "left": "append",
            "right": None,
        },
        {
            "step_id": "publish",
            "field": "suffix",
            "name": "publish · suffix",
            "change": "removed",
            "left": " [ready]",
            "right": None,
        },
        {
            "step_id": "review",
            "field": "operation",
            "name": "review · operation",
            "change": "added",
            "left": None,
            "right": "append",
        },
        {
            "step_id": "review",
            "field": "suffix",
            "name": "review · suffix",
            "change": "added",
            "left": None,
            "right": " [checked]",
        },
    ]
    assert comparison["summary"] == {
        "status": "changed",
        "step_count": 4,
        "changed_steps": 2,
        "added_steps": 1,
        "removed_steps": 1,
        "parameter_differences": 6,
        "failures": 0,
    }
    assert steps["research"]["left"]["step_url"] == (
        f"/run-replay/{before['run_id']}#run-step-research"
    )
    assert steps["research"]["left"]["error"] is None

    assert run_replay_main(["history", "--runs", str(runs)]) == 0
    history = json.loads(capsys.readouterr().out)
    assert {run["run_id"] for run in history} == {before["run_id"], after["run_id"]}

    assert run_replay_main([
        "compare", before["run_id"], after["run_id"],
        "--runs", str(runs), "--artifacts", str(artifacts),
    ]) == 0
    rendered = capsys.readouterr().out
    assert "步骤 research：changed" in rendered
    assert (
        'input：{"dependencies": {}, "payload": {"input": "May", "operation": "copy"}}'
        in rendered
    )
    assert "步骤 publish：removed" in rendered
    assert "此运行中没有此步骤" in rendered
    assert f"/run-replay/{before['run_id']}" in rendered

    assert run_replay_main([
        "compare", before["run_id"], after["run_id"],
        "--runs", str(runs), "--artifacts", str(artifacts), "--format", "json",
    ]) == 0
    cli_comparison = json.loads(capsys.readouterr().out)
    assert cli_comparison["steps"] == comparison["steps"]


def test_comparison_includes_persisted_failure_details_and_replay_inputs(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps({
            "schema_version": 1,
            "id": "failure-case",
            "tasks": [{"id": "draft", "payload": {"operation": "copy", "input": "original"}}],
        }),
        encoding="utf-8",
    )
    original = create_run(workflow, runs=runs, artifacts=artifacts)
    original_path = runs / f"{original['run_id']}.json"
    original_record = json.loads(original_path.read_text(encoding="utf-8"))
    original_record["status"] = "failed"
    original_record["steps"]["draft"]["status"] = "failed"
    original_record["outcomes"]["outcomes"][0].update(
        {"state": "failed", "error": "RuntimeError: unavailable"}
    )
    original_path.write_text(json.dumps(original_record), encoding="utf-8")

    replay = create_run(workflow, runs=runs, artifacts=artifacts)
    replay_path = runs / f"{replay['run_id']}.json"
    replay_record = json.loads(replay_path.read_text(encoding="utf-8"))
    replay_record["kind"] = "replay"
    replay_record["input_overrides"] = {"draft": "revised"}
    replay_record["workflow"]["tasks"][0]["payload"]["input"] = "revised"
    replay_path.write_text(json.dumps(replay_record), encoding="utf-8")

    comparison = RunComparisonStore(runs, artifacts).compare(
        original["run_id"], replay["run_id"]
    )

    assert comparison["parameters"]["right"]["draft"]["input"] == "revised"
    assert comparison["parameters"]["differences"] == [{
        "step_id": "draft",
        "field": "input",
        "name": "draft · input",
        "change": "changed",
        "left": "original",
        "right": "revised",
    }]
    assert comparison["steps"][0]["left"]["error"] == "RuntimeError: unavailable"
    assert comparison["failures"] == [{
        "run_id": original["run_id"],
        "step_id": "draft",
        "status": "failed",
        "error": "RuntimeError: unavailable",
        "detail_url": f"/run-replay/{original['run_id']}",
        "step_url": f"/run-replay/{original['run_id']}#run-step-draft",
    }]
    assert comparison["summary"]["failures"] == 1
