import json
import sys

from omniagent.cli import main


def test_cli_replays_from_an_edited_step_and_saves_a_comparable_result(
    tmp_path, monkeypatch, capsys
):
    workflow = "examples/run-replay/workflow.json"
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
        main()
        return json.loads(capsys.readouterr().out)

    source = invoke("create", "--workflow", workflow, "--runs", str(runs),
                    "--artifacts", str(artifacts))
    listed = invoke("list", source["run_id"], "--runs", str(runs))
    assert [step["step_id"] for step in listed["steps"]] == ["research", "draft", "publish"]
    assert all(step["replayable"] for step in listed["steps"])

    plan = invoke("plan", source["run_id"], "--step", "draft",
                  "--input", '"Revised launch note."', "--runs", str(runs),
                  "--artifacts", str(artifacts))
    assert plan["boundary_step"] == "draft"
    assert plan["execute_steps"] == ["draft", "publish"]
    assert plan["reuse_steps"] == ["research"]
    assert plan["original_input"] == {
        "research": "The launch is scheduled for 18 June."
    }

    replay = invoke("replay", source["run_id"], "--step", "draft",
                    "--input", '"Revised launch note."', "--runs", str(runs),
                    "--artifacts", str(artifacts))
    assert replay["status"] == "succeeded"
    assert replay["original_run_id"] == source["run_id"]
    assert replay["replay_run_id"] != source["run_id"]
    assert replay["boundary"]["step_id"] == "draft"
    assert replay["boundary"]["original_output"] == (
        "Launch update: The launch is scheduled for 18 June."
    )
    assert replay["boundary"]["replay_output"] == "Launch update: Revised launch note."
    assert replay["executed_steps"] == ["draft", "publish"]
    assert replay["reused_steps"] == ["research"]
    original_artifact = replay["boundary"]["original_artifact"]["digest"]
    replay_artifact = replay["boundary"]["replay_artifact"]["digest"]
    assert original_artifact != replay_artifact

    original = invoke("show", source["run_id"], "--runs", str(runs),
                      "--artifacts", str(artifacts))
    candidate = invoke("show", replay["replay_run_id"], "--runs", str(runs),
                       "--artifacts", str(artifacts))
    assert original["steps"][1]["output"] == replay["boundary"]["original_output"]
    assert candidate["steps"][1]["output"] == replay["boundary"]["replay_output"]
    assert candidate["steps"][0]["output_artifact"] == original["steps"][0]["output_artifact"]
    assert candidate["steps"][1]["output_artifact"]["producer_run"] == replay["replay_run_id"]
