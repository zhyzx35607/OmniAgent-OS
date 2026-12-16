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


def test_cli_replays_historical_saved_workflow_and_compares_outputs(
    tmp_path, monkeypatch, capsys
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "historical-launch",
                "objective": "Prepare the launch update",
                "tasks": [
                    {
                        "id": "research",
                        "payload": {
                            "operation": "copy",
                            "input": "The launch is scheduled for 18 June.",
                        },
                    },
                    {
                        "id": "publish",
                        "depends_on": ["research"],
                        "payload": {"operation": "prefix", "prefix": "Launch update: "},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
        main()
        return capsys.readouterr().out

    source = json.loads(
        invoke(
            "create",
            "--workflow",
            str(workflow),
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        )
    )
    workflow.unlink()

    replay = json.loads(
        invoke(
            "replay",
            source["run_id"],
            "--input",
            'research="The launch moves to 25 June."',
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        )
    )
    assert replay["run_id"] != source["run_id"]
    assert replay["source_run_id"] == source["run_id"]

    comparison = invoke(
        "compare",
        source["run_id"],
        replay["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    assert "状态：succeeded  ↔  succeeded" in comparison
    assert "最终结果：有差异" in comparison
    assert "The launch is scheduled for 18 June." in comparison
    assert "Launch update: The launch moves to 25 June." in comparison


def test_cli_exports_saved_run_as_markdown_and_html(tmp_path, monkeypatch, capsys):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "omniagent",
            "run-replay",
            "create",
            "--workflow",
            "examples/run-replay/workflow.json",
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ],
    )
    main()
    run = json.loads(capsys.readouterr().out)
    run_id = run["run_id"]

    for format_name, suffix in (("markdown", ".md"), ("html", ".html")):
        output = tmp_path / f"report{suffix}"
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "omniagent",
                "run-report",
                run_id,
                "--format",
                format_name,
                "--output",
                str(output),
                "--runs",
                str(runs),
                "--artifacts",
                str(artifacts),
            ],
        )
        main()
        result = json.loads(capsys.readouterr().out)
        report = output.read_text(encoding="utf-8")

        assert result["运行编号"] == run_id
        assert result["报告文件"] == str(output)
        assert "research" in report
        assert "The launch is scheduled for 18 June." in report
        assert "Launch update: The launch is scheduled for 18 June." in report
