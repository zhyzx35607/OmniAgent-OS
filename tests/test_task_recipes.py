import json

import pytest

from omniagent.artifact_store import ArtifactRef, FileArtifactStore
from omniagent.distributed_execution import EventLog
from omniagent.task_recipes import (
    RecipeField,
    TaskRecipe,
    TaskRecipeStore,
    submit_recipe,
)
from omniagent.task_recipes.cli import main as recipe_cli


def test_selected_fields_render_and_require_explicit_values():
    recipe = TaskRecipe.from_task(
        name="Summarize a text file",
        instructions="Summarize this report for finance.",
        fields=[{"name": "audience", "label": "Audience", "source": "finance"}],
    )

    assert recipe.render({"audience": "engineering"}) == "Summarize this report for engineering."
    with pytest.raises(ValueError, match="required"):
        recipe.render({"audience": ""})
    with pytest.raises(ValueError, match="unknown recipe fields"):
        recipe.render({"unselected": "value"})


def test_recipe_persistence_drops_credentials_and_run_inputs(tmp_path):
    recipe = TaskRecipe.create(
        name="Summarize",
        description="local task",
        instruction_template="Summarize {{document}}. Authorization: Bearer abc123",
        fields=[RecipeField("document", "Text file", kind="attachment")],
    )
    store = TaskRecipeStore(tmp_path / "recipes")
    store.save(recipe)
    store.record_run(
        recipe.id,
        {
            "run_id": "fresh-run",
            "status": "completed",
            "request": "private source text",
            "output": "private model output",
            "artifacts": [{"secret": "must not be stored"}],
        },
    )

    definition_path = store.recipes_dir / f"{recipe.id}.json"
    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    history = store.run_history(recipe.id)
    assert "abc123" not in definition_path.read_text(encoding="utf-8")
    assert "source_run_id" not in definition
    assert set(history[0]) == {"created_at", "run_id", "status"}
    assert history[0]["run_id"] == "fresh-run"
    assert "private source text" not in json.dumps(history)
    assert store.get(recipe.id).to_dict() == definition


def test_submission_uses_fresh_runs_and_preserves_recipe_approval(tmp_path):
    recipe = TaskRecipe.create(
        name="Summarize text",
        instruction_template="Summarize this local text file:\n{{document}}",
        fields=[RecipeField("document", "Text file", kind="attachment")],
    )
    paths = {
        "trace_path": tmp_path / "runs.sqlite",
        "scheduler_path": tmp_path / "scheduler.jsonl",
        "artifacts_path": tmp_path / "artifacts",
        "offline": True,
    }

    pending = submit_recipe(recipe, {"document": "Alpha source."}, **paths)
    assert pending["status"] == "approval_required"
    assert EventLog(paths["scheduler_path"]).replay()["tasks"] == {}

    first = submit_recipe(recipe, {"document": "Alpha source."}, approved=True, **paths)
    second = submit_recipe(recipe, {"document": "Beta source."}, approved=True, **paths)
    assert first["run_id"] != second["run_id"]
    assert first["status"] == second["status"] == "completed"
    assert "Alpha source." in first["output"]
    assert "Beta source." in second["output"]

    artifact = ArtifactRef.from_dict(second["artifacts"][0])
    output = b"".join(FileArtifactStore(paths["artifacts_path"]).open(artifact))
    assert b"Beta source." in output
    task = EventLog(paths["scheduler_path"]).replay()["tasks"][second["run_id"]]
    assert task["status"] == "completed"


def test_recipe_cli_lists_and_runs_a_text_attachment(tmp_path, capsys):
    store = TaskRecipeStore(tmp_path / "recipes")
    recipe = TaskRecipe.create(
        name="Summarize a file",
        instruction_template="Summarize:\n{{document}}",
        fields=[RecipeField("document", "Text file", kind="attachment")],
    )
    store.save(recipe)
    file_path = tmp_path / "report.txt"
    file_path.write_text("A different source document.", encoding="utf-8")

    assert recipe_cli(["list", "--store", str(store.root)]) == 0
    assert json.loads(capsys.readouterr().out)[0]["id"] == recipe.id

    assert recipe_cli(
        [
            "run",
            recipe.id,
            "--file",
            f"document={file_path}",
            "--offline",
            "--approve",
            "--store",
            str(store.root),
            "--trace",
            str(tmp_path / "cli-trace.sqlite"),
            "--scheduler",
            str(tmp_path / "cli-scheduler.jsonl"),
            "--artifacts",
            str(tmp_path / "cli-artifacts"),
        ]
    ) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "completed"
    assert result["artifacts"]
    assert store.run_history(recipe.id)[0]["run_id"] == result["run_id"]
