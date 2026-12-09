from __future__ import annotations

import json
import re
from datetime import datetime

import pytest

from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore
from omniagent.workflow_input_presets import WorkflowInputPresetStore


def test_presets_create_list_update_copy_and_delete(tmp_path):
    store = WorkflowInputPresetStore(tmp_path / "workflow-input-presets")
    supplied_values = {"document": "原始内容", "count": "3"}

    created = store.create("file-summary", "  简洁摘要  ", supplied_values)
    supplied_values["document"] = "调用方后续修改"

    assert re.fullmatch(r"[0-9a-f]{32}", created["id"])
    assert created["name"] == "简洁摘要"
    assert created["values"] == {"document": "原始内容", "count": "3"}
    assert set(created) == {"id", "name", "values", "created_at", "updated_at"}
    datetime.fromisoformat(created["created_at"])
    datetime.fromisoformat(created["updated_at"])
    assert store.list("file-summary") == [created]

    duplicate = store.copy("file-summary", created["id"])
    assert duplicate["id"] != created["id"]
    assert duplicate["name"] == "简洁摘要 副本"
    assert duplicate["values"] == created["values"]

    updated = store.update(
        "file-summary", created["id"], "会议摘要", {"document": "新内容", "count": "5"}
    )
    assert updated["id"] == created["id"]
    assert updated["created_at"] == created["created_at"]
    assert updated["name"] == "会议摘要"
    assert updated["values"] == {"document": "新内容", "count": "5"}
    after_update = store.list("file-summary")
    assert len(after_update) == 2
    assert {preset["id"] for preset in after_update} == {
        created["id"], duplicate["id"]
    }

    store.delete("file-summary", duplicate["id"])
    assert store.list("file-summary") == [updated]


def test_presets_reject_invalid_workflow_ids_names_and_values(tmp_path):
    store = WorkflowInputPresetStore(tmp_path / "workflow-input-presets")

    with pytest.raises(ValueError):
        store.create("../outside", "无效工作流", {})
    with pytest.raises(ValueError):
        store.create("file-summary", "   ", {})
    with pytest.raises(ValueError):
        store.create("file-summary", "错误输入", ["not", "an", "object"])
    with pytest.raises(ValueError):
        store.create("file-summary", "非 JSON 输入", {"count": float("nan")})


def test_run_history_keeps_actual_inputs_and_reads_legacy_records(tmp_path):
    store = TaskRecipeStore(tmp_path / "recipes")
    recipe = TaskRecipe.create(
        name="本地摘要",
        instruction_template="摘要：{{document}}",
        fields=[RecipeField("document", "文件内容")],
    )
    store.save(recipe)

    history_path = store.history_dir / f"{recipe.id}.jsonl"
    history_path.write_text(
        json.dumps(
            {
                "run_id": "old-run",
                "status": "completed",
                "created_at": "2026-01-01T00:00:00+00:00",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    inputs = {"document": "这次运行实际使用的正文"}
    store.record_run(
        recipe.id,
        {"run_id": "new-run", "status": "completed", "inputs": inputs},
    )

    history = store.run_history(recipe.id)
    assert history[0]["run_id"] == "old-run"
    assert history[1]["run_id"] == "new-run"
    assert history[1]["inputs"] == inputs
