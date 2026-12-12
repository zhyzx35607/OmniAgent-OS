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
