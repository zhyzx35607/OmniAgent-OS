import json

import pytest

from omniagent.run_comparison import RunComparisonStore
from omniagent.run_replay import create_run
from omniagent.run_replay.cli import main as run_replay_main


@pytest.fixture
def executed_comparison_runs(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    records = []
    for workflow_id, objective, source, terminal in (
        ("baseline", "Prepare the May launch", "May", "publish"),
        ("candidate", "Review the June launch", "June", "review"),
        ("alternate", "Archive the July launch", "July", "archive"),
    ):
        workflow = tmp_path / f"{workflow_id}.json"
        workflow.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "id": workflow_id,
                    "objective": objective,
                    "tasks": [
                        {"id": "source", "payload": {"operation": "copy", "input": source}},
                        {
                            "id": terminal,
                            "depends_on": ["source"],
                            "payload": {"operation": "prefix", "prefix": f"{workflow_id}: "},
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        run = create_run(workflow, runs=runs, artifacts=artifacts)
        record_path = runs / f"{run['run_id']}.json"
        records.append(json.loads(record_path.read_text(encoding="utf-8")))
    return RunComparisonStore(runs, artifacts), records


@pytest.mark.parametrize("run_indices", [(0, 2, 1), (2, 0)])
def test_compare_many_preserves_baseline_order_and_binary_results(
    executed_comparison_runs, run_indices
):
    store, saved_records = executed_comparison_runs
    records = [saved_records[index] for index in run_indices]
    run_ids = [record["run_id"] for record in records]

    comparison = store.compare_many(run_ids)

    assert set(comparison) == {"baseline_run_id", "runs", "comparisons"}
    assert comparison["baseline_run_id"] == run_ids[0]
    assert [run["run_id"] for run in comparison["runs"]] == run_ids
    assert comparison["comparisons"] == [
        store.compare(run_ids[0], run_id) for run_id in run_ids[1:]
    ]
    for run, record in zip(comparison["runs"], records, strict=True):
        workflow = record["workflow"]
        terminal = workflow["tasks"][-1]
        source = workflow["tasks"][0]["payload"]["input"]
        assert run == {
            "run_id": record["run_id"],
            "status": "succeeded",
            "kind": "original",
            "detail_url": f"/run-replay/{record['run_id']}",
            "step_count": 2,
            "duration": pytest.approx(record["duration_ms"] / 1000),
            "objective": workflow["objective"],
            "final_result": {
                "status": "succeeded",
                "outputs": {terminal["id"]: f"{workflow['id']}: {source}"},
            },
        }
    baseline_terminal = records[0]["workflow"]["tasks"][-1]["id"]
    for candidate, record in zip(comparison["comparisons"], records[1:], strict=True):
        candidate_terminal = record["workflow"]["tasks"][-1]["id"]
        steps = {step["step_id"]: step for step in candidate["steps"]}
        assert candidate["objective"]["changed"] is True
        assert candidate["final_result"]["changed"] is True
        assert steps["source"]["change"] == "changed"
        assert {"input", "output"} <= set(steps["source"]["differences"])
        assert steps[baseline_terminal]["change"] == "removed"
        assert steps[candidate_terminal]["change"] == "added"


@pytest.mark.parametrize(
    ("run_ids", "message"),
    [
        (None, "运行 ID 必须是列表"),
        ("run-id", "运行 ID 必须是列表"),
        ([], "至少需要两个运行 ID"),
        (["first"], "至少需要两个运行 ID"),
        (["first", "first"], "运行 ID 不能重复"),
        (["first", "second", "first"], "运行 ID 不能重复"),
        (["first", None], "运行 ID 必须是非空字符串"),
        (["first", " "], "运行 ID 必须是非空字符串"),
    ],
)
def test_compare_many_validates_run_ids_before_loading(tmp_path, run_ids, message):
    store = RunComparisonStore(tmp_path / "runs", tmp_path / "artifacts")

    with pytest.raises(ValueError, match=message):
        store.compare_many(run_ids)


@pytest.mark.parametrize("missing_index", [0, 2])
def test_compare_many_propagates_missing_run_errors(executed_comparison_runs, missing_index):
    store, records = executed_comparison_runs
    run_ids = [record["run_id"] for record in records]
    (store.runs_dir / f"{run_ids[missing_index]}.json").unlink()

    with pytest.raises(ValueError, match=f"saved run {run_ids[missing_index]} was not found"):
        store.compare_many(run_ids)


@pytest.mark.parametrize("corrupt_index", [0, 2])
@pytest.mark.parametrize("corruption", ["json", "record", "workflow"])
def test_compare_many_propagates_corrupt_run_errors(
    executed_comparison_runs, corrupt_index, corruption
):
    store, records = executed_comparison_runs
    record = records[corrupt_index]
    record_path = store.runs_dir / f"{record['run_id']}.json"
    if corruption == "json":
        record_path.write_text("{", encoding="utf-8")
        error_type = json.JSONDecodeError
        message = "Expecting property name"
    else:
        if corruption == "record":
            record["schema_version"] = 999
            message = "invalid run record"
        else:
            record["workflow"] = None
            message = "no workflow definition"
        record_path.write_text(json.dumps(record), encoding="utf-8")
        error_type = ValueError

    with pytest.raises(error_type, match=message):
        store.compare_many([record["run_id"] for record in records])


@pytest.mark.parametrize(
    ("duration_fields", "expected"),
    [
        ({"duration": 1.25, "duration_seconds": 2.5, "duration_ms": 3000}, 1.25),
        ({"duration": "bad", "duration_seconds": 2.5, "duration_ms": 3000}, 2.5),
        ({"duration": True, "duration_seconds": -1, "duration_ms": 3000}, 3.0),
        ({"duration": 0, "duration_ms": 3000}, 0),
        ({"duration": True, "duration_seconds": -1, "duration_ms": "bad"}, None),
        ({}, None),
    ],
)
def test_run_summary_normalizes_total_duration_for_binary_and_many_comparisons(
    executed_comparison_runs, duration_fields, expected
):
    store, records = executed_comparison_runs
    record = records[1]
    for key in ("duration", "duration_seconds", "duration_ms"):
        record.pop(key, None)
    record.update(duration_fields)
    record_path = store.runs_dir / f"{record['run_id']}.json"
    record_path.write_text(json.dumps(record), encoding="utf-8")
    run_ids = [record["run_id"] for record in records]

    comparison = store.compare_many(run_ids)

    assert comparison["runs"][1]["duration"] == expected
    assert comparison["comparisons"][0]["right"]["duration"] == expected
    assert store.compare(run_ids[1], run_ids[2])["left"]["duration"] == expected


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
                "objective": "Prepare the May launch",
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
                "objective": "Review the June launch",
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

    assert comparison["objective"] == {
        "left": "Prepare the May launch",
        "right": "Review the June launch",
        "changed": True,
    }
    assert comparison["final_result"] == {
        "left": {
            "status": "succeeded",
            "outputs": {"publish": "Draft: May [ready]"},
        },
        "right": {
            "status": "succeeded",
            "outputs": {"review": "Review: June [checked]"},
        },
        "changed": True,
    }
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

    assert (
        run_replay_main(
            [
                "compare",
                before["run_id"],
                after["run_id"],
                "--runs",
                str(runs),
                "--artifacts",
                str(artifacts),
            ]
        )
        == 0
    )
    rendered = capsys.readouterr().out
    assert "任务目标：有差异" in rendered
    assert "Prepare the May launch" in rendered
    assert "最终结果：有差异" in rendered
    assert "步骤 research：有变化" in rendered
    assert (
        '输入：{"dependencies": {}, "payload": {"input": "May", "operation": "copy"}}' in rendered
    )
    assert "步骤 publish：已移除" in rendered
    assert "此运行中没有此步骤" in rendered
    assert f"/run-replay/{before['run_id']}" in rendered

    assert (
        run_replay_main(
            [
                "compare",
                before["run_id"],
                after["run_id"],
                "--runs",
                str(runs),
                "--artifacts",
                str(artifacts),
                "--format",
                "json",
            ]
        )
        == 0
    )
    cli_comparison = json.loads(capsys.readouterr().out)
    assert cli_comparison["steps"] == comparison["steps"]
    assert cli_comparison["objective"] == comparison["objective"]
    assert cli_comparison["final_result"] == comparison["final_result"]

    report_path = tmp_path / "comparison.md"
    assert (
        run_replay_main(
            [
                "compare",
                before["run_id"],
                after["run_id"],
                "--runs",
                str(runs),
                "--artifacts",
                str(artifacts),
                "--format",
                "markdown",
                "--output",
                str(report_path),
            ]
        )
        == 0
    )
    assert capsys.readouterr().out == f"已保存 Markdown 比较报告：{report_path}\n"
    report = report_path.read_text(encoding="utf-8")
    assert report.startswith(f"# 运行比较：{before['run_id']} ↔ {after['run_id']}\n")
    assert "运行状态：成功 ↔ 成功" in report
    assert "耗时（秒）" in report
    assert "有变化" in report


def test_objective_only_change_marks_comparison_changed(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow_paths = [tmp_path / "left.json", tmp_path / "right.json"]
    for workflow_path, workflow_id, objective in zip(
        workflow_paths,
        ("left", "right"),
        ("Summarize the release", "Summarize the release clearly"),
        strict=True,
    ):
        workflow_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "id": workflow_id,
                    "objective": objective,
                    "tasks": [{"id": "summary", "payload": {"operation": "copy", "input": "same"}}],
                }
            ),
            encoding="utf-8",
        )

    left_run = create_run(workflow_paths[0], runs=runs, artifacts=artifacts)
    right_run = create_run(workflow_paths[1], runs=runs, artifacts=artifacts)
    for run in (left_run, right_run):
        record_path = runs / f"{run['run_id']}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        for step in record["steps"].values():
            step["duration_ms"] = 0
        record_path.write_text(json.dumps(record), encoding="utf-8")

    comparison = RunComparisonStore(runs, artifacts).compare(
        left_run["run_id"], right_run["run_id"]
    )

    assert comparison["objective"] == {
        "left": "Summarize the release",
        "right": "Summarize the release clearly",
        "changed": True,
    }
    assert comparison["final_result"] == {
        "left": {"status": "succeeded", "outputs": {"summary": "same"}},
        "right": {"status": "succeeded", "outputs": {"summary": "same"}},
        "changed": False,
    }
    assert comparison["summary"] == {
        "status": "changed",
        "step_count": 1,
        "changed_steps": 0,
        "added_steps": 0,
        "removed_steps": 0,
        "parameter_differences": 0,
        "failures": 0,
    }


def test_objective_falls_back_from_run_to_task_and_workflow_metadata(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "objective-fallback",
                "objective": "Workflow objective",
                "tasks": [{"id": "result", "payload": {"operation": "copy", "input": "same"}}],
            }
        ),
        encoding="utf-8",
    )

    runs_by_level = {}
    for level in ("run", "task", "workflow"):
        run = create_run(workflow, runs=runs, artifacts=artifacts)
        runs_by_level[level] = run
        record_path = runs / f"{run['run_id']}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        if level == "run":
            record["objective"] = "Run objective"
            record["task_goal"] = "Lower-priority run goal"
            record["task"] = {"objective": "Task objective"}
        elif level == "task":
            record["task"] = {"objective": "Task objective"}
        record_path.write_text(json.dumps(record), encoding="utf-8")

    store = RunComparisonStore(runs, artifacts)
    run_to_task = store.compare(runs_by_level["run"]["run_id"], runs_by_level["task"]["run_id"])
    task_to_workflow = store.compare(
        runs_by_level["task"]["run_id"], runs_by_level["workflow"]["run_id"]
    )

    assert run_to_task["objective"] == {
        "left": "Run objective",
        "right": "Task objective",
        "changed": True,
    }
    assert task_to_workflow["objective"] == {
        "left": "Task objective",
        "right": "Workflow objective",
        "changed": True,
    }


def test_final_result_includes_each_successful_dag_terminal(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "branching.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "branching",
                "tasks": [
                    {"id": "source", "payload": {"operation": "copy", "input": "source"}},
                    {
                        "id": "left-terminal",
                        "depends_on": ["source"],
                        "payload": {"operation": "prefix", "prefix": "left: "},
                    },
                    {
                        "id": "right-terminal",
                        "depends_on": ["source"],
                        "payload": {"operation": "append", "suffix": " :right"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    run = create_run(workflow, runs=runs, artifacts=artifacts)
    comparison = RunComparisonStore(runs, artifacts).compare(run["run_id"], run["run_id"])

    assert comparison["final_result"] == {
        "left": {
            "status": "succeeded",
            "outputs": {
                "left-terminal": "left: source",
                "right-terminal": "source :right",
            },
        },
        "right": {
            "status": "succeeded",
            "outputs": {
                "left-terminal": "left: source",
                "right-terminal": "source :right",
            },
        },
        "changed": False,
    }


def test_old_run_without_objective_metadata_reports_none(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "legacy.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "legacy",
                "tasks": [{"id": "result", "payload": {"operation": "copy", "input": "done"}}],
            }
        ),
        encoding="utf-8",
    )

    run = create_run(workflow, runs=runs, artifacts=artifacts)
    comparison = RunComparisonStore(runs, artifacts).compare(run["run_id"], run["run_id"])

    assert comparison["objective"] == {"left": None, "right": None, "changed": False}
    assert comparison["summary"]["status"] == "unchanged"


def test_comparison_includes_persisted_failure_details_and_replay_inputs(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "failure-case",
                "tasks": [{"id": "draft", "payload": {"operation": "copy", "input": "original"}}],
            }
        ),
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

    comparison = RunComparisonStore(runs, artifacts).compare(original["run_id"], replay["run_id"])

    assert comparison["parameters"]["right"]["draft"]["input"] == "revised"
    assert comparison["parameters"]["differences"] == [
        {
            "step_id": "draft",
            "field": "input",
            "name": "draft · input",
            "change": "changed",
            "left": "original",
            "right": "revised",
        }
    ]
    assert comparison["steps"][0]["left"]["error"] == "RuntimeError: unavailable"
    assert comparison["failures"] == [
        {
            "run_id": original["run_id"],
            "step_id": "draft",
            "status": "failed",
            "error": "RuntimeError: unavailable",
            "detail_url": f"/run-replay/{original['run_id']}",
            "step_url": f"/run-replay/{original['run_id']}#run-step-draft",
        }
    ]
    assert comparison["summary"]["failures"] == 1


def test_comparison_tracks_artifact_availability_and_missing_terminal_outputs(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "availability.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "availability",
                "tasks": [
                    {"id": "source", "payload": {"operation": "copy", "input": "value"}},
                    {"id": "nullable", "payload": {"operation": "copy", "input": None}},
                ],
            }
        ),
        encoding="utf-8",
    )

    valid = create_run(workflow, runs=runs, artifacts=artifacts)
    missing = create_run(workflow, runs=runs, artifacts=artifacts)
    missing_path = runs / f"{missing['run_id']}.json"
    missing_record = json.loads(missing_path.read_text(encoding="utf-8"))
    missing_record["steps"].pop("source")
    missing_record["steps"]["nullable"]["output_ref"] = None
    for key in ("duration", "duration_seconds", "duration_ms"):
        missing_record["steps"]["nullable"].pop(key, None)
    missing_path.write_text(json.dumps(missing_record), encoding="utf-8")

    store = RunComparisonStore(runs, artifacts)
    valid_comparison = store.compare(valid["run_id"], valid["run_id"])
    valid_steps = {step["step_id"]: step for step in valid_comparison["steps"]}
    assert valid_steps["nullable"]["left"]["output"] is None
    assert valid_steps["nullable"]["left"]["output_available"] is True
    assert valid_comparison["final_result"]["left"] == {
        "status": "succeeded",
        "outputs": {"source": "value", "nullable": None},
    }

    comparison = store.compare(valid["run_id"], missing["run_id"])
    steps = {step["step_id"]: step for step in comparison["steps"]}
    assert steps["source"]["right"]["status"] == "missing"
    assert steps["source"]["right"]["duration"] is None
    assert steps["source"]["right"]["input_available"] is False
    assert steps["source"]["right"]["output_available"] is False
    assert {"input", "output"} <= set(steps["source"]["differences"])
    assert steps["nullable"]["right"]["output"] is None
    assert steps["nullable"]["right"]["output_available"] is False
    assert steps["nullable"]["right"]["duration"] is None
    assert steps["nullable"]["change"] == "changed"
    assert "output" in steps["nullable"]["differences"]
    assert comparison["final_result"]["right"] == {
        "status": "succeeded",
        "outputs": {},
        "missing_outputs": ["nullable", "source"],
    }

    corrupt_workflow = tmp_path / "corrupt.json"
    corrupt_workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "corrupt",
                "tasks": [
                    {"id": "source", "payload": {"operation": "copy", "input": "corrupt"}},
                    {"id": "nullable", "payload": {"operation": "copy", "input": None}},
                ],
            }
        ),
        encoding="utf-8",
    )
    corrupt = create_run(corrupt_workflow, runs=runs, artifacts=artifacts)
    corrupt_path = runs / f"{corrupt['run_id']}.json"
    corrupt_record = json.loads(corrupt_path.read_text(encoding="utf-8"))
    corrupt_ref = corrupt_record["steps"]["source"]["output_ref"]
    corrupt_object = (
        artifacts
        / "objects"
        / corrupt_ref["digest"][7:9]
        / corrupt_ref["digest"][9:]
    )
    corrupt_object.write_bytes(b"not valid json")

    corrupt_comparison = store.compare(corrupt["run_id"], corrupt["run_id"])
    corrupt_steps = {step["step_id"]: step for step in corrupt_comparison["steps"]}
    assert corrupt_steps["source"]["left"]["output"] is None
    assert corrupt_steps["source"]["left"]["output_available"] is False
    assert corrupt_comparison["final_result"]["left"] == {
        "status": "succeeded",
        "outputs": {"nullable": None},
        "missing_outputs": ["source"],
    }


def test_comparison_reports_conditionally_skipped_steps(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "conditional.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "conditional",
                "tasks": [
                    {"id": "source", "payload": {"operation": "copy", "input": "value"}},
                    {
                        "id": "success_branch",
                        "depends_on": ["source"],
                        "payload": {
                            "operation": "copy",
                            "input": "success",
                            "condition": {"task": "source", "state": "succeeded"},
                        },
                    },
                    {
                        "id": "failure_branch",
                        "depends_on": ["source"],
                        "payload": {
                            "operation": "copy",
                            "input": "failure",
                            "condition": {"task": "source", "state": "failed"},
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    run = create_run(workflow, runs=runs, artifacts=artifacts)
    comparison = RunComparisonStore(runs, artifacts).compare(run["run_id"], run["run_id"])
    steps = {step["step_id"]: step for step in comparison["steps"]}

    assert steps["failure_branch"]["left"]["status"] == "skipped"
    assert steps["failure_branch"]["left"]["input_available"] is False


def test_duration_compatibility_falls_back_to_legacy_numeric_fields(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"
    workflow = tmp_path / "duration.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "duration",
                "tasks": [{"id": "result", "payload": {"operation": "copy", "input": "same"}}],
            }
        ),
        encoding="utf-8",
    )

    left = create_run(workflow, runs=runs, artifacts=artifacts)
    right = create_run(workflow, runs=runs, artifacts=artifacts)
    left_path = runs / f"{left['run_id']}.json"
    right_path = runs / f"{right['run_id']}.json"
    left_record = json.loads(left_path.read_text(encoding="utf-8"))
    right_record = json.loads(right_path.read_text(encoding="utf-8"))
    left_record["steps"]["result"].update(
        {"duration": 1.25, "duration_seconds": 2.5, "duration_ms": 3000}
    )
    right_record["steps"]["result"].update(
        {"duration": "bad", "duration_seconds": 2.5, "duration_ms": 3000}
    )
    left_path.write_text(json.dumps(left_record), encoding="utf-8")
    right_path.write_text(json.dumps(right_record), encoding="utf-8")

    store = RunComparisonStore(runs, artifacts)
    comparison = store.compare(left["run_id"], right["run_id"])
    step = comparison["steps"][0]
    assert step["left"]["duration"] == 1.25
    assert step["right"]["duration"] == 2.5
    assert step["differences"] == ["duration"]

    right_record["steps"]["result"]["duration_seconds"] = -1
    right_path.write_text(json.dumps(right_record), encoding="utf-8")
    comparison = store.compare(left["run_id"], right["run_id"])
    assert comparison["steps"][0]["right"]["duration"] == 3.0

    right_record["steps"]["result"].update(
        {"duration": True, "duration_ms": "bad"}
    )
    right_path.write_text(json.dumps(right_record), encoding="utf-8")
    comparison = store.compare(left["run_id"], right["run_id"])
    assert comparison["steps"][0]["right"]["duration"] is None

    for duration_fields, expected in (({}, None), ({"duration": None}, None), ({"duration": 0}, 0)):
        for key in ("duration", "duration_seconds", "duration_ms"):
            right_record["steps"]["result"].pop(key, None)
        right_record["steps"]["result"].update(duration_fields)
        right_path.write_text(json.dumps(right_record), encoding="utf-8")
        comparison = store.compare(left["run_id"], right["run_id"])
        assert comparison["steps"][0]["right"]["duration"] == expected


def test_run_history_filters_metadata_dates_and_legacy_records(tmp_path):
    runs = tmp_path / "runs"
    artifacts = tmp_path / "artifacts"

    def create_history_run(
        workflow_id, workflow_name, task_name, created_at, *, failed=False, legacy=False
    ):
        workflow = tmp_path / f"{workflow_id}.json"
        task = {
            "id": "review",
            "name": task_name,
            "payload": {"operation": "copy", "input": "ready"},
        }
        if failed:
            task["required_capabilities"] = ["unavailable-capability"]
        workflow.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "id": workflow_id,
                    "name": workflow_name,
                    "tasks": [task],
                }
            ),
            encoding="utf-8",
        )
        run = create_run(workflow, runs=runs, artifacts=artifacts)
        record_path = runs / f"{run['run_id']}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        if legacy:
            record.pop("created_at")
        else:
            record["created_at"] = created_at
        record_path.write_text(json.dumps(record), encoding="utf-8")
        return run

    quarterly = create_history_run(
        "quarterly-planning",
        "Quarterly Planning",
        "Northstar Brief",
        "2025-03-01T00:00:00+00:00",
    )
    support = create_history_run(
        "customer-support",
        "Customer Support",
        "Northstar Escalation",
        "2025-03-15T12:30:00+00:00",
    )
    failed = create_history_run(
        "launch-readiness",
        "Launch Readiness",
        "Unavailable Review",
        "2025-03-31T23:59:59+00:00",
        failed=True,
    )
    legacy = create_history_run(
        "legacy-workflow",
        "Legacy Workflow",
        "Northstar Archive",
        None,
        legacy=True,
    )

    store = RunComparisonStore(runs, artifacts)
    all_runs = store.list_runs()
    assert {run["run_id"] for run in all_runs} == {
        quarterly["run_id"],
        support["run_id"],
        failed["run_id"],
        legacy["run_id"],
    }
    quarterly_summary = next(
        run for run in all_runs if run["run_id"] == quarterly["run_id"]
    )
    assert {
        key: quarterly_summary[key]
        for key in (
            "run_id",
            "workflow_id",
            "workflow_name",
            "status",
            "kind",
            "source_run_id",
            "created_at",
            "step_count",
            "detail_url",
        )
    } == {
        "run_id": quarterly["run_id"],
        "workflow_id": "quarterly-planning",
        "workflow_name": "Quarterly Planning",
        "status": "succeeded",
        "kind": "original",
        "source_run_id": None,
        "created_at": "2025-03-01T00:00:00+00:00",
        "step_count": 1,
        "detail_url": f"/run-replay/{quarterly['run_id']}",
    }

    assert {run["run_id"] for run in store.list_runs(name="quarterly")} == {
        quarterly["run_id"]
    }
    assert {run["run_id"] for run in store.list_runs(name="NORTHSTAR")} == {
        quarterly["run_id"],
        support["run_id"],
        legacy["run_id"],
    }
    assert {run["run_id"] for run in store.list_runs(status="failed")} == {
        failed["run_id"]
    }
    assert {run["run_id"] for run in store.list_runs(status="succeeded")} == {
        quarterly["run_id"],
        support["run_id"],
        legacy["run_id"],
    }
    assert {
        run["run_id"]
        for run in store.list_runs(start="2025-03-01", end="2025-03-31")
    } == {quarterly["run_id"], support["run_id"], failed["run_id"]}
    assert {
        run["run_id"]
        for run in store.list_runs(
            start="2025-03-15T12:30:00+00:00",
            end="2025-03-15T12:30:00+00:00",
        )
    } == {support["run_id"]}
