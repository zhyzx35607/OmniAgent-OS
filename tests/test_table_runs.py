from __future__ import annotations

import csv
import io
import tempfile
from pathlib import Path

import pytest

from omniagent.table_runs import TableRunService
from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore
from omniagent.trace import EventLedger


def _exercise_table_run_trial_batch_export_and_corrected_retry(tmp_path: Path):
    recipe = TaskRecipe.create(
        name="本地文本整理",
        instruction_template="请整理下面的文本。\n\n待整理文本：\n{{document}}",
        fields=[RecipeField("document", "待整理文本")],
    )
    TaskRecipeStore(tmp_path / "task-recipes").save(recipe)
    service = TableRunService(tmp_path)
    csv_text = (
        "编号,内容\n"
        "记录-01,图书馆将在六月开放周末阅读区。\n"
        "记录-02,[[业务失败]] 需要修正的文本。\n"
    )

    preview = service.preview(recipe.id, csv_text, {"document": "内容"}, "编号")
    assert preview["row_count"] == 2
    assert preview["mapping"] == {"document": "内容"}

    trial = service.trial(
        recipe.id,
        csv_text,
        {"document": "内容"},
        [2],
        id_column="编号",
    )
    assert trial["rows"][0]["status"] == "completed"
    assert trial["rows"][0]["row_id"] == "记录-01"
    assert not list((tmp_path / "table-runs").glob("*.json"))

    batch = service.create(
        recipe.id,
        csv_text,
        {"document": "内容"},
        id_column="编号",
        source_name="五行示例.csv",
    )
    service.start(batch["id"])
    completed = service.wait(batch["id"], timeout=10)
    assert [row["status"] for row in completed["rows"]] == ["completed", "failed"]
    assert completed["rows"][0]["run_id"] != trial["rows"][0]["run_id"]
    assert all(row["run_id"] for row in completed["rows"])

    failed = completed["rows"][1]
    old_run_id = failed["run_id"]
    with pytest.raises(ValueError, match="原始行标识"):
        service.retry(batch["id"], [3], row_updates={"3": {"编号": "更换后的标识"}})
    unchanged = service.get(batch["id"])["rows"][1]
    assert unchanged["row_id"] == "记录-02"
    assert unchanged["status"] == "failed"
    service.retry(
        batch["id"],
        [3],
        row_updates={"3": {"内容": "修正后的文本将在九月整理完成。"}},
    )
    final = service.wait(batch["id"], timeout=10)
    row = final["rows"][1]
    assert row["status"] == "completed"
    assert len(row["attempts"]) == 2
    assert row["attempts"][0]["run_id"] == old_run_id
    assert row["run_id"] != old_run_id
    history_ids = {
        item["run_id"] for item in service.recipe_store.run_history(recipe.id)
    }
    assert {trial["rows"][0]["run_id"], old_run_id, row["run_id"]} <= history_ids
    old_events = EventLedger(tmp_path / "task-recipe-traces.sqlite").events(old_run_id)
    assert any(event.kind == "run.failed" for event in old_events)

    exported = list(csv.DictReader(io.StringIO(service.export_csv(batch["id"], ["输出"]))))
    assert [item["原始行标识"] for item in exported] == ["记录-01", "记录-02"]
    assert [item["运行编号"] for item in exported] == [
        final["rows"][0]["run_id"],
        final["rows"][1]["run_id"],
    ]
    assert all(item["运行链接"].endswith(item["运行编号"]) for item in exported)
    assert "六月开放周末阅读区" in exported[0]["输出"]
    assert "修正后的文本" in exported[1]["输出"]


def test_table_run_trial_batch_export_and_corrected_retry():
    temporary_root = Path(__file__).resolve().parents[1] / ".test-tmp"
    temporary_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="table-runs-", dir=temporary_root) as temporary:
        _exercise_table_run_trial_batch_export_and_corrected_retry(Path(temporary))
