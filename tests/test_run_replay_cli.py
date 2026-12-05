import json
import sys

from omniagent.cli import main


def test_cli_reviews_and_replays_saved_run_with_an_input_override(tmp_path, monkeypatch, capsys):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
        main()
        return json.loads(capsys.readouterr().out)

    source = invoke("create", "--workflow", "examples/run-replay/workflow.json",
                    "--runs", str(runs), "--artifacts", str(artifacts))
    override = 'research="The launch moves to 25 June."'
    plan = invoke("plan", source["run_id"], "--input", override,
                  "--runs", str(runs), "--artifacts", str(artifacts))
    assert plan["inputs"][0]["value"] == "The launch moves to 25 June."
    assert plan["inputs"][0]["source"] == "override"

    replay = invoke("replay", source["run_id"], "--input", override,
                    "--runs", str(runs), "--artifacts", str(artifacts))
    assert replay["status"] == "succeeded"
    assert replay["run_id"] != source["run_id"]
    assert replay["source_run_id"] == source["run_id"]
    details = invoke("show", replay["run_id"], "--runs", str(runs),
                     "--artifacts", str(artifacts))
    assert details["steps"][1]["output"] == (
        "Launch update: The launch moves to 25 June."
    )
