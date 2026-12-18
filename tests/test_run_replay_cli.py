import json
import shlex
import sys

import pytest

from omniagent.cli import main
from omniagent.run_replay import cli as run_replay_cli


def test_cli_timeline_sorts_steps_by_start_order(tmp_path, monkeypatch, capsys):
    timeline = {
        "run_id": "run-123",
        "status": "succeeded",
        "steps": [
            {
                "step_id": "second",
                "status": "succeeded",
                "start_order": 2,
                "step_started_at": "2026-12-17T12:00:02+00:00",
                "duration_ms": 2250,
            },
            {
                "step_id": "first",
                "status": "failed",
                "start_order": 1,
                "step_started_at": "2026-12-17T12:00:01+00:00",
                "duration_ms": 500,
            },
        ],
    }
    calls = []
    runs = tmp_path / "runs"

    def run_timeline(run_id, *, runs):
        calls.append((run_id, runs))
        return timeline

    monkeypatch.setattr(run_replay_cli, "run_timeline", run_timeline)
    monkeypatch.setattr(
        sys,
        "argv",
        ["omniagent", "run-replay", "timeline", "run-123", "--runs", str(runs)],
    )

    main()

    output = capsys.readouterr().out
    assert calls == [("run-123", runs)]
    assert output.index("1 | first | 失败（failed）") < output.index(
        "2 | second | 成功（succeeded）"
    )
    assert "2026-12-17T12:00:01+00:00" in output
    assert "0.500 秒" in output
    assert "2.250 秒" in output


def test_cli_timeline_explains_missing_legacy_fields_and_steps(
    tmp_path, monkeypatch, capsys
):
    timeline = {
        "run_id": "legacy-run",
        "status": "succeeded",
        "steps": [{"step_id": "legacy-step", "status": "succeeded"}],
        "missing_steps": ["not-in-record"],
    }
    monkeypatch.setattr(run_replay_cli, "run_timeline", lambda run_id, *, runs: timeline)
    monkeypatch.setattr(
        sys,
        "argv",
        ["omniagent", "run-replay", "timeline", "legacy-run", "--runs", str(tmp_path)],
    )

    main()

    output = capsys.readouterr().out
    assert "legacy-step | 成功（succeeded） | 未记录 | 未记录" in output
    assert "记录缺少步骤：not-in-record" in output
    assert "可能是旧记录" in output
    assert "运行记录不完整" not in output


def test_cli_timeline_distinguishes_incomplete_records(tmp_path, monkeypatch, capsys):
    timeline = {
        "run_id": "partial-run",
        "status": "failed",
        "record_complete": False,
        "steps": [
            {
                "step_id": "partial-step",
                "status": "running",
                "record_complete": False,
            }
        ],
    }
    monkeypatch.setattr(run_replay_cli, "run_timeline", lambda run_id, *, runs: timeline)
    monkeypatch.setattr(
        sys,
        "argv",
        ["omniagent", "run-replay", "timeline", "partial-run", "--runs", str(tmp_path)],
    )

    main()

    output = capsys.readouterr().out
    assert "运行记录不完整，以上时间线可能只包含部分步骤" in output
    assert "以下步骤记录不完整：partial-step" in output


def test_cli_reviews_and_replays_saved_run_with_an_input_override(tmp_path, monkeypatch, capsys):
    runs = tmp_path / "run records"
    artifacts = tmp_path / "artifact store"

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
        main()
        return json.loads(capsys.readouterr().out)

    def invoke_command(command):
        monkeypatch.setattr(sys, "argv", shlex.split(command))
        main()
        return capsys.readouterr().out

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
    assert details["status"] == "succeeded"
    assert details["失败步骤"] == []
    assert details["错误摘要"] == "没有失败或超时步骤"
    assert details["steps"][1]["output"] == (
        "Launch update: The launch moves to 25 June."
    )

    review_arguments = shlex.split(details["replay_action"]["review"])
    assert review_arguments == [
        "omniagent",
        "run-replay",
        "plan",
        replay["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    ]
    plan = json.loads(invoke_command(details["replay_action"]["review"]))
    assert plan["source_run_id"] == replay["run_id"]

    launch_arguments = shlex.split(details["replay_action"]["launch"])
    assert launch_arguments == [
        "omniagent",
        "run-replay",
        "rerun",
        replay["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    ]
    rerun_summary = invoke_command(details["replay_action"]["launch"])
    assert f"来源运行 ID：{replay['run_id']}" in rerun_summary
    assert "新运行状态：成功（succeeded）" in rerun_summary


def test_cli_show_handles_missing_historical_input_and_keeps_rerun_available(
    tmp_path, monkeypatch, capsys
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "missing-historical-input",
                "tasks": [
                    {
                        "id": "copy",
                        "payload": {
                            "operation": "copy",
                            "input": "Configured input remains available",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
        main()
        return capsys.readouterr().out

    def invoke_command(command):
        monkeypatch.setattr(sys, "argv", shlex.split(command))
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
    record_path = runs / f"{source['run_id']}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["steps"]["copy"].pop("input_ref")
    record_path.write_text(json.dumps(record), encoding="utf-8")

    shown = json.loads(
        invoke(
            "show",
            source["run_id"],
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        )
    )
    assert shown["steps"][0]["input"] is None
    assert shown["steps"][0]["input_artifact"] is None
    assert shlex.split(shown["replay_action"]["review"])[2] == "plan"
    assert shlex.split(shown["replay_action"]["launch"])[2] == "rerun"

    plan = json.loads(invoke_command(shown["replay_action"]["review"]))
    assert plan["inputs"] == [
        {
            "step_id": "copy",
            "value": "Configured input remains available",
            "source": "configured",
        }
    ]
    rerun_summary = invoke_command(shown["replay_action"]["launch"])
    assert "新运行状态：成功（succeeded）" in rerun_summary


def test_cli_rerun_reports_source_and_new_run_statuses_and_output_paths(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "rerun-output-locations",
                "tasks": [
                    {
                        "id": "publish",
                        "payload": {
                            "operation": "write_file",
                            "filename": "result.txt",
                            "input": "Generated content",
                        },
                    }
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
    assert source["status"] == "succeeded"

    rerun_output = invoke(
        "rerun",
        source["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    source_output_path = str(
        tmp_path / "workflow-output" / source["run_id"] / "result.txt"
    )
    assert source_output_path in rerun_output
    assert source["run_id"] in rerun_output
    source_output_file = tmp_path / "workflow-output" / source["run_id"] / "result.txt"
    assert source_output_file.is_file()

    rerun_records = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in runs.glob("*.json")
    ]
    rerun_details = next(
        record
        for record in rerun_records
        if record.get("source_run_id") == source["run_id"]
    )
    new_output_path = str(
        tmp_path / "workflow-output" / rerun_details["run_id"] / "result.txt"
    )
    assert rerun_details["run_id"] != source["run_id"]
    assert rerun_details["status"] == "succeeded"
    assert rerun_details["source_run_id"] == source["run_id"]
    rerun_show = json.loads(
        invoke(
            "show",
            rerun_details["run_id"],
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        )
    )
    assert rerun_show["已生成成果路径"] == [new_output_path]
    assert new_output_path in rerun_output
    new_output_file = (
        tmp_path / "workflow-output" / rerun_details["run_id"] / "result.txt"
    )
    assert new_output_file.is_file()
    assert rerun_output.count("succeeded") + rerun_output.count("成功") >= 2


def test_cli_rerun_accepts_corrected_input_override(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "rerun-input-override",
                "tasks": [
                    {
                        "id": "publish",
                        "payload": {
                            "operation": "write_file",
                            "filename": "result.txt",
                            "input": "Original content",
                        },
                    }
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
    corrected_content = "Corrected content"
    invoke(
        "rerun",
        source["run_id"],
        "--input",
        f"publish={json.dumps(corrected_content)}",
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )

    rerun_record = next(
        json.loads(path.read_text(encoding="utf-8"))
        for path in runs.glob("*.json")
        if path.name != f"{source['run_id']}.json"
    )
    assert rerun_record["kind"] == "replay"
    assert rerun_record["status"] == "succeeded"
    assert rerun_record["source_run_id"] == source["run_id"]
    assert rerun_record["input_overrides"] == {"publish": corrected_content}
    assert rerun_record["workflow"]["tasks"][0]["payload"]["input"] == corrected_content
    output_path = (
        tmp_path
        / "workflow-output"
        / rerun_record["run_id"]
        / "result.txt"
    )
    assert output_path.read_text(encoding="utf-8") == corrected_content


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
    assert "运行状态：成功  ↔  成功" in comparison
    assert "比较摘要：有差异" in comparison
    assert "最终结果：有差异" in comparison
    assert "The launch is scheduled for 18 June." in comparison
    assert "Launch update: The launch moves to 25 June." in comparison


def test_cli_compare_localizes_step_changes_and_summary(tmp_path, monkeypatch, capsys):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow_paths = [tmp_path / "left.json", tmp_path / "right.json"]
    workflows = [
        {
            "schema_version": 1,
            "id": "left",
            "objective": "Compare localized steps",
            "tasks": [
                {"id": "stable", "payload": {"operation": "copy", "input": "same"}},
                {"id": "changed", "payload": {"operation": "copy", "input": "before"}},
                {"id": "removed", "payload": {"operation": "copy", "input": "gone"}},
            ],
        },
        {
            "schema_version": 1,
            "id": "right",
            "objective": "Compare localized steps",
            "tasks": [
                {"id": "stable", "payload": {"operation": "copy", "input": "same"}},
                {"id": "changed", "payload": {"operation": "copy", "input": "after"}},
                {"id": "added", "payload": {"operation": "copy", "input": "new"}},
            ],
        },
    ]
    for path, workflow in zip(workflow_paths, workflows, strict=True):
        path.write_text(json.dumps(workflow), encoding="utf-8")

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
        main()
        return capsys.readouterr()

    created = []
    for workflow_path in workflow_paths:
        created.append(
            json.loads(
                invoke(
                    "create",
                    "--workflow",
                    str(workflow_path),
                    "--runs",
                    str(runs),
                    "--artifacts",
                    str(artifacts),
                ).out
            )
        )

    for run in created:
        record_path = runs / f"{run['run_id']}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        for step in record["steps"].values():
            step["duration_ms"] = 0
        record_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    comparison = invoke(
        "compare",
        created[0]["run_id"],
        created[1]["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    ).out

    assert "运行状态：成功  ↔  成功" in comparison
    assert "比较摘要：有差异" in comparison
    assert "步骤总数：4，有变化：1，新增：1，移除：1，未变化：1" in comparison
    assert "步骤 stable：未变化" in comparison
    assert "步骤 changed：有变化" in comparison
    assert "差异：输入, 输出" in comparison
    assert "步骤 removed：已移除" in comparison
    assert "步骤 added：新增" in comparison


def test_cli_compare_supports_multiple_runs_and_formats(tmp_path, monkeypatch, capsys):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow_paths = [tmp_path / f"run-{index}.json" for index in range(3)]
    workflows = [
        {
            "schema_version": 1,
            "id": "baseline",
            "objective": "Baseline objective",
            "tasks": [
                {"id": "stable", "payload": {"operation": "copy", "input": "same"}},
                {"id": "changed", "payload": {"operation": "copy", "input": "before"}},
                {"id": "removed", "payload": {"operation": "copy", "input": "gone"}},
            ],
        },
        {
            "schema_version": 1,
            "id": "candidate-one",
            "objective": "Candidate one objective",
            "tasks": [
                {"id": "stable", "payload": {"operation": "copy", "input": "same"}},
                {"id": "changed", "payload": {"operation": "copy", "input": "after"}},
                {"id": "added", "payload": {"operation": "copy", "input": "new"}},
            ],
        },
        {
            "schema_version": 1,
            "id": "candidate-two",
            "objective": "Candidate two objective",
            "tasks": [
                {"id": "stable", "payload": {"operation": "copy", "input": "same"}},
                {"id": "changed", "payload": {"operation": "copy", "input": "final"}},
                {"id": "third-only", "payload": {"operation": "copy", "input": "extra"}},
            ],
        },
    ]
    for path, workflow in zip(workflow_paths, workflows, strict=True):
        path.write_text(json.dumps(workflow), encoding="utf-8")

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
        main()
        return capsys.readouterr()

    created = []
    for index, workflow_path in enumerate(workflow_paths):
        created.append(
            json.loads(
                invoke(
                    "create",
                    "--workflow",
                    str(workflow_path),
                    "--runs",
                    str(runs),
                    "--artifacts",
                    str(artifacts),
                ).out
            )
        )
        record_path = runs / f"{created[-1]['run_id']}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["duration_ms"] = 1500 + index * 1000
        for step in record["steps"].values():
            step["duration_ms"] = 1000
        record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

    run_ids = [run["run_id"] for run in created]
    store_arguments = ["--runs", str(runs), "--artifacts", str(artifacts)]
    json_output = invoke("compare", *run_ids, *store_arguments, "--format", "json")
    result = json.loads(json_output.out)
    assert result["baseline_run_id"] == run_ids[0]
    assert [run["run_id"] for run in result["runs"]] == run_ids
    assert [run["duration"] for run in result["runs"]] == [1.5, 2.5, 3.5]
    assert [run["objective"] for run in result["runs"]] == [
        "Baseline objective",
        "Candidate one objective",
        "Candidate two objective",
    ]
    assert len(result["comparisons"]) == 2
    assert all("final_result" in run and "detail_url" in run for run in result["runs"])

    text_output = invoke("compare", *run_ids, *store_arguments).out
    assert "| 总耗时（秒） | 1.5 | 2.5 | 3.5 |" in text_output
    assert (
        "| 任务目标 | Baseline objective | Candidate one objective | Candidate two objective |"
        in text_output
    )
    assert "| changed |" in text_output
    assert "差异字段：输入, 输出" in text_output
    assert "此运行中没有此步骤" in text_output
    assert "新增；差异字段：步骤" in text_output

    markdown_output = invoke(
        "compare", *run_ids, *store_arguments, "--format", "markdown"
    ).out
    assert "## 按步骤对齐（相对基准）" in markdown_output
    assert "| changed |" in markdown_output
    report_path = tmp_path / "comparison.md"
    saved = invoke(
        "compare",
        *run_ids,
        *store_arguments,
        "--format",
        "markdown",
        "--output",
        str(report_path),
    )
    assert f"已保存 Markdown 比较报告：{report_path}" in saved.out
    assert report_path.read_text(encoding="utf-8") == markdown_output

    missing_run_id = "f" * 32
    with pytest.raises(SystemExit) as missing_error:
        invoke(
            "compare", *run_ids[:2], missing_run_id, *store_arguments, "--format", "json"
        )
    assert missing_error.value.code == 2
    assert json.loads(capsys.readouterr().err) == {"error": f"未找到运行记录 {missing_run_id}。"}

    with pytest.raises(SystemExit) as duplicate_error:
        invoke("compare", run_ids[0], run_ids[1], run_ids[1], *store_arguments)
    assert duplicate_error.value.code == 2
    assert json.loads(capsys.readouterr().err) == {"error": f"运行 ID 不可重复：{run_ids[1]}。"}

    third_record_path = runs / f"{run_ids[2]}.json"
    third_record = json.loads(third_record_path.read_text(encoding="utf-8"))
    third_record["schema_version"] = 999
    third_record_path.write_text(json.dumps(third_record), encoding="utf-8")
    with pytest.raises(SystemExit) as invalid_error:
        invoke("compare", *run_ids, *store_arguments)
    assert invalid_error.value.code == 2
    assert json.loads(capsys.readouterr().err) == {
        "error": f"运行记录 {run_ids[2]} 无效或已损坏。"
    }


def test_cli_compare_reports_missing_run_in_chinese(tmp_path, monkeypatch, capsys):
    missing_run_id = "f" * 32
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "omniagent",
            "run-replay",
            "compare",
            missing_run_id,
            "e" * 32,
            "--runs",
            str(tmp_path / "runs"),
            "--artifacts",
            str(tmp_path / "artifacts"),
        ],
    )

    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {"error": f"未找到运行记录 {missing_run_id}。"}


def test_cli_compare_explains_invalid_run_id_in_chinese(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "omniagent",
            "run-replay",
            "compare",
            "invalid-id",
            "e" * 32,
            "--runs",
            str(tmp_path / "runs"),
            "--artifacts",
            str(tmp_path / "artifacts"),
        ],
    )

    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "error": "运行 ID 格式无效，应为 32 位小写十六进制字符串。"
    }


def test_cli_show_summarizes_failures_and_generated_file_paths(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "show-summary",
                "max_concurrency": 2,
                "tasks": [
                    {
                        "id": "unavailable",
                        "required_capabilities": ["unavailable-capability"],
                        "payload": {"operation": "copy", "input": "unused"},
                    },
                    {
                        "id": "publish",
                        "payload": {
                            "operation": "write_file",
                            "filename": "result.txt",
                            "input": "Generated content",
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
        main()
        return json.loads(capsys.readouterr().out)

    created = invoke(
        "create",
        "--workflow",
        str(workflow),
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    shown = invoke(
        "show",
        created["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )

    assert shown["失败步骤"] == [
        {
            "步骤ID": "unavailable",
            "状态": "失败",
            "错误": "missing capabilities: unavailable-capability",
        }
    ]
    assert shown["错误摘要"] == (
        "步骤 unavailable 失败：missing capabilities: unavailable-capability"
    )
    assert shlex.split(shown["replay_action"]["review"]) == [
        "omniagent",
        "run-replay",
        "plan",
        created["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    ]
    assert shlex.split(shown["replay_action"]["launch"]) == [
        "omniagent",
        "run-replay",
        "rerun",
        created["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    ]
    assert shown["已生成成果路径"] == [
        str(tmp_path / "workflow-output" / created["run_id"] / "result.txt")
    ]

    (tmp_path / "workflow-output" / created["run_id"] / "result.txt").unlink()
    shown_after_removal = invoke(
        "show",
        created["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    assert shown_after_removal["已生成成果路径"] == []


def test_cli_show_marks_missing_legacy_failure_error_as_unrecorded(
    tmp_path, monkeypatch, capsys
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "legacy-failure",
                "tasks": [
                    {
                        "id": "unavailable",
                        "required_capabilities": ["unavailable-capability"],
                        "payload": {"operation": "copy", "input": "unused"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
        main()
        return json.loads(capsys.readouterr().out)

    created = invoke(
        "create",
        "--workflow",
        str(workflow),
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    record_path = runs / f"{created['run_id']}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["outcomes"]["outcomes"][0].pop("error")
    record_path.write_text(json.dumps(record), encoding="utf-8")

    shown = invoke(
        "show",
        created["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )

    assert shown["失败步骤"][0]["错误"] == "历史运行记录未保存错误信息"
    assert shown["错误摘要"] == "步骤 unavailable 失败：历史运行记录未保存错误信息"


def test_cli_show_redacts_credentials_from_failure_details(
    tmp_path, monkeypatch, capsys
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "credential-redaction",
                "tasks": [
                    {
                        "id": "unavailable",
                        "required_capabilities": ["unavailable-capability"],
                        "payload": {"operation": "copy", "input": "unused"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", "run-replay", *arguments])
        main()
        return json.loads(capsys.readouterr().out)

    created = invoke(
        "create",
        "--workflow",
        str(workflow),
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    record_path = runs / f"{created['run_id']}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["outcomes"]["outcomes"][0]["error"] = (
        "request failed with api_key=top-secret and Bearer bearer-secret"
    )
    record_path.write_text(json.dumps(record), encoding="utf-8")

    shown = invoke(
        "show",
        created["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )

    safe_error = (
        "request failed with api_key=[redacted] and Bearer [redacted]"
    )
    assert shown["steps"][0]["error"] == safe_error
    assert shown["失败步骤"][0]["错误"] == safe_error
    assert shown["错误摘要"] == f"步骤 unavailable 失败：{safe_error}"
    assert "top-secret" not in json.dumps(shown)
    assert "bearer-secret" not in json.dumps(shown)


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


def test_cli_report_export_omits_environment_mapping(
    tmp_path, monkeypatch, capsys
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "environment-redaction",
                "tasks": [
                    {
                        "id": "copy-input",
                        "payload": {
                            "operation": "copy",
                            "input": {
                                "request": {"token_count": 17},
                                "environment": {
                                    "OPENAI_API_KEY": "environment-api-secret",
                                    "APP_PASSWORD": "environment-password-secret",
                                    "PUBLIC_MODE": "preview",
                                    "token_count": 17,
                                }
                            },
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "omniagent",
            "run-replay",
            "create",
            "--workflow",
            str(workflow),
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ],
    )
    main()
    run = json.loads(capsys.readouterr().out)

    for format_name, suffix in (("markdown", ".md"), ("html", ".html")):
        output = tmp_path / f"environment-report{suffix}"
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "omniagent",
                "run-report",
                run["run_id"],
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
        report = output.read_text(encoding="utf-8")

        assert "environment-api-secret" not in report
        assert "environment-password-secret" not in report
        assert "OPENAI_API_KEY" not in report
        assert "APP_PASSWORD" not in report
        assert "PUBLIC_MODE" not in report
        assert "preview" not in report
        assert "token_count" in report
        assert "17" in report

    output = tmp_path / "environment-run.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "omniagent",
            "run-replay",
            "export",
            run["run_id"],
            "--format",
            "json",
            "--output",
            str(output),
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ],
    )
    main()
    exported = json.loads(output.read_text(encoding="utf-8"))
    exported_text = output.read_text(encoding="utf-8")

    assert exported["run_id"] == run["run_id"]
    assert "environment-api-secret" not in exported_text
    assert "environment-password-secret" not in exported_text
    assert "OPENAI_API_KEY" not in exported_text
    assert "APP_PASSWORD" not in exported_text
    assert "PUBLIC_MODE" not in exported_text
    assert "preview" not in exported_text
    assert "token_count" in exported_text
    assert "17" in exported_text


def test_cli_exports_saved_run_as_json_and_markdown(tmp_path, monkeypatch, capsys):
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
    run_id = json.loads(capsys.readouterr().out)["run_id"]

    for format_name, suffix in (("json", ".json"), ("markdown", ".md")):
        output = tmp_path / f"run-export{suffix}"
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "omniagent",
                "run-replay",
                "export",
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
        assert capsys.readouterr().out == f"已导出运行记录：{output}\n"
        exported = output.read_text(encoding="utf-8")

        if format_name == "json":
            detail = json.loads(exported)
            assert detail["run_id"] == run_id
            assert detail["steps"][-1]["output"] == (
                "Launch update: The launch is scheduled for 18 June. [ready]"
            )
        else:
            assert "# 工作流运行报告：" in exported
            assert "The launch is scheduled for 18 June." in exported


def test_cli_history_summarizes_runs_links_to_show_and_handles_empty_results(
    tmp_path, monkeypatch, capsys
):
    runs = tmp_path / "custom runs"
    artifacts = tmp_path / "custom artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "history-summary",
                "name": "History Summary Workflow",
                "tasks": [
                    {
                        "id": "summary",
                        "name": "History Summary Task",
                        "payload": {"operation": "copy", "input": "ready"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", *arguments])
        main()
        return capsys.readouterr()

    created = json.loads(
        invoke(
            "run-replay",
            "create",
            "--workflow",
            str(workflow),
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ).out
    )
    record = json.loads(
        (runs / f"{created['run_id']}.json").read_text(encoding="utf-8")
    )
    record["kind"] = "retry"
    record["source_run_id"] = "source-run-id"
    (runs / f"{created['run_id']}.json").write_text(
        json.dumps(record), encoding="utf-8"
    )

    history = invoke(
        "run-replay",
        "history",
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
        "--name",
        "summary workflow",
        "--status",
        "succeeded",
        "--format",
        "text",
    )
    assert "运行历史（共 1 条）" in history.out
    assert "History Summary Workflow" in history.out
    assert "成功" in history.out
    assert "类型：重试运行" in history.out
    assert "来源运行 ID：source-run-id" in history.out
    assert record["created_at"] in history.out
    assert "步骤数：1" in history.out
    assert f"/run-replay/{created['run_id']}" in history.out
    detail_line = next(
        line for line in history.out.splitlines() if line.startswith("  查看详情：")
    )
    detail_command = detail_line.split("：", 1)[1].strip()
    detail_arguments = shlex.split(detail_command)
    assert detail_arguments == [
        "omniagent",
        "run-replay",
        "show",
        created["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    ]

    shown = invoke(*detail_arguments[1:])
    details = json.loads(shown.out)
    assert details["run_id"] == created["run_id"]
    assert details["status"] == "succeeded"

    empty_text = invoke(
        "run-replay",
        "history",
        "--runs",
        str(runs),
        "--name",
        "no-such-workflow",
        "--format",
        "text",
    )
    assert "未找到符合条件的运行记录" in empty_text.out

    empty_json = invoke(
        "run-replay",
        "history",
        "--runs",
        str(runs),
        "--name",
        "no-such-workflow",
        "--format",
        "json",
    )
    assert json.loads(empty_json.out) == []
    assert "未找到符合条件的运行记录" in empty_json.err


def test_cli_filters_saved_run_logs_and_exports_markdown(
    tmp_path, monkeypatch, capsys
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", *arguments])
        main()
        return capsys.readouterr()

    created = json.loads(
        invoke(
            "run-replay",
            "create",
            "--workflow",
            "examples/run-replay/workflow.json",
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ).out
    )

    filtered = json.loads(
        invoke(
            "run-replay",
            "logs",
            created["run_id"],
            "--step",
            "publish",
            "--steps",
            "research",
            "draft",
            "--status",
            "succeeded",
            "--keyword",
            "LAUNCH",
            "--keyword",
            "ready",
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ).out
    )
    assert filtered["match_count"] == 1
    assert filtered["filters"] == {
        "step_ids": ["publish", "research", "draft"],
        "status": "succeeded",
        "keywords": ["LAUNCH", "ready"],
    }
    assert [step["step_id"] for step in filtered["steps"]] == ["publish"]
    assert "[ready]" in filtered["steps"][0]["output"]

    output = tmp_path / "filtered-logs.md"
    exported = invoke(
        "run-replay",
        "filter",
        created["run_id"],
        "--keyword",
        "launch",
        "--format",
        "markdown",
        "--output",
        str(output),
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    markdown = output.read_text(encoding="utf-8")
    assert exported.out == f"已保存筛选日志：{output}\n"
    assert "# 运行日志：" in markdown
    assert "### `research`" in markdown
    assert "### `draft`" in markdown
    assert "### `publish`" in markdown

    empty = json.loads(
        invoke(
            "run-replay",
            "logs",
            created["run_id"],
            "--step",
            "not-a-step",
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ).out
    )
    assert empty["match_count"] == 0
    assert empty["steps"] == []


def test_cli_log_filter_preserves_run_wide_failure_context(
    tmp_path, monkeypatch, capsys
):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "filtered-failure-context",
                "tasks": [
                    {
                        "id": "selected",
                        "payload": {"operation": "copy", "input": "visible"},
                    },
                    {
                        "id": "broken",
                        "required_capabilities": ["unavailable-capability"],
                        "payload": {"operation": "copy", "input": "unused"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", *arguments])
        main()
        return capsys.readouterr()

    created = json.loads(
        invoke(
            "run-replay",
            "create",
            "--workflow",
            str(workflow),
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ).out
    )
    filtered = json.loads(
        invoke(
            "run-replay",
            "logs",
            created["run_id"],
            "--step",
            "selected",
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ).out
    )

    assert [step["step_id"] for step in filtered["steps"]] == ["selected"]
    assert filtered["failed_steps"] == [
        {
            "步骤ID": "broken",
            "状态": "失败",
            "错误": "missing capabilities: unavailable-capability",
        }
    ]
    assert "broken 失败" in filtered["error_summary"]


def test_cli_log_export_includes_generated_file_path(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "log-file-location",
                "tasks": [
                    {
                        "id": "publish",
                        "payload": {
                            "operation": "write_file",
                            "filename": "final.txt",
                            "input": "Final content",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["omniagent", *arguments])
        main()
        return capsys.readouterr()

    created = json.loads(
        invoke(
            "run-replay",
            "create",
            "--workflow",
            str(workflow),
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ).out
    )
    exported = invoke(
        "run-replay",
        "logs",
        created["run_id"],
        "--format",
        "markdown",
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )

    output_path = tmp_path / "workflow-output" / created["run_id"] / "final.txt"
    assert output_path.is_file()
    assert str(output_path) in exported.out
    assert "输出产物：" in exported.out
    assert "## 已生成成果路径" in exported.out

    json_export = invoke(
        "run-replay",
        "logs",
        created["run_id"],
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    assert str(output_path) in json_export.out
    assert json.loads(json_export.out)["generated_output_paths"] == [str(output_path)]
