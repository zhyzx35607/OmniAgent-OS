from omniagent.run_replay import create_run, plan_saved_replay, replay_saved_run, show_run


def test_full_replay_uses_saved_workflow_and_links_both_runs(tmp_path):
    source = create_run(
        "examples/run-replay/workflow.json",
        runs=tmp_path / "runs",
        artifacts=tmp_path / "artifacts",
    )
    options = {
        "input_overrides": {"research": "The launch moves to 25 June."},
        "runs": tmp_path / "runs",
        "artifacts": tmp_path / "artifacts",
    }

    plan = plan_saved_replay(
        source["run_id"], input_overrides=options["input_overrides"], runs=options["runs"]
    )
    assert plan["source_run_id"] == source["run_id"]
    assert plan["inputs"][0] == {
        "step_id": "research",
        "value": "The launch moves to 25 June.",
        "source": "override",
    }
    assert plan["execute_steps"] == ["research", "draft", "publish"]
    assert plan["workflow"]["tasks"][0]["payload"]["input"] == (
        "The launch moves to 25 June."
    )

    replay = replay_saved_run(source["run_id"], **options)
    assert replay["run_id"] != source["run_id"]
    assert replay["source_run_id"] == source["run_id"]
    assert replay["status"] == "succeeded"

    saved_source = show_run(source["run_id"], runs=tmp_path / "runs",
                            artifacts=tmp_path / "artifacts")
    saved_replay = show_run(replay["run_id"], runs=tmp_path / "runs",
                            artifacts=tmp_path / "artifacts")
    assert saved_source["linked_runs"] == {
        "source_run_id": None,
        "replay_run_ids": [replay["run_id"]],
        "retry_run_ids": [],
    }
    assert saved_source["replay_action"]["review"] == (
        f"omniagent run-replay plan {source['run_id']} --runs {tmp_path / 'runs'} "
        f"--artifacts {tmp_path / 'artifacts'}"
    )
    assert saved_source["replay_action"]["launch"] == (
        f"omniagent run-replay rerun {source['run_id']} --runs {tmp_path / 'runs'} "
        f"--artifacts {tmp_path / 'artifacts'}"
    )
    assert saved_replay["linked_runs"]["source_run_id"] == source["run_id"]
    assert saved_replay["steps"][0]["output"] == "The launch moves to 25 June."
    assert saved_replay["steps"][1]["output"] == (
        "Launch update: The launch moves to 25 June."
    )
    assert saved_replay["steps"][2]["output"] == (
        "Launch update: The launch moves to 25 June. [ready]"
    )
    assert all(step["output_artifact"]["producer_run"] == replay["run_id"]
               for step in saved_replay["steps"])
