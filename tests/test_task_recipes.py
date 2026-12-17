import json

import pytest

from omniagent.artifact_store import ArtifactRef, FileArtifactStore
from omniagent.cli import main as omniagent_cli
from omniagent.distributed_execution import EventLog
from omniagent.task_recipes import (
    RecipeField,
    TaskRecipe,
    TaskRecipeStore,
    submit_recipe,
)
from omniagent.task_recipes.cli import main as recipe_cli


def _folder_task_run(tmp_path, monkeypatch, *, status="succeeded"):
    import omniagent.folder_tasks.manager as manager_module
    from omniagent.folder_tasks.manager import FolderTaskManager

    def run_selected(documents, instruction, *, status_callback, **kwargs):
        outcomes = {}
        for document in documents:
            status_callback(document.document_id, "running", None)
            if status == "succeeded":
                outcomes[document.document_id] = {
                    "status": "succeeded",
                    "text": "Private source summarized.",
                }
            else:
                outcomes[document.document_id] = {
                    "status": "failed",
                    "error": {"type": "test_failure", "message": "expected failure"},
                }
        return {"documents": outcomes}

    monkeypatch.setattr(manager_module, "run_documents", run_selected)
    data_dir = tmp_path / "folder-data"
    manager = FolderTaskManager(data_dir)
    run = manager.start_run(
        "Summarize this report for finance.",
        [{"path": "private/report.txt", "content": "CONFIDENTIAL SOURCE CONTENT"}],
    )
    manager.wait(run["run_id"])
    return data_dir, manager.get_run(run["run_id"])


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


def test_recipe_cli_reruns_saved_inputs_with_overrides_and_redaction(tmp_path, capsys):
    store = TaskRecipeStore(tmp_path / "recipes")
    recipe = TaskRecipe.create(
        name="Summarize a file for an audience",
        instruction_template="Summarize for {{audience}}:\n{{document}}",
        fields=[
            RecipeField("audience", "Audience"),
            RecipeField("document", "Text file", kind="attachment"),
        ],
    )
    store.save(recipe)
    original_file = tmp_path / "original.txt"
    original_file.write_text("Original source.", encoding="utf-8")
    replacement_file = tmp_path / "replacement.txt"
    replacement_file.write_text("Replacement source.", encoding="utf-8")
    run_options = [
        "--store",
        str(store.root),
        "--trace",
        str(tmp_path / "rerun-trace.sqlite"),
        "--scheduler",
        str(tmp_path / "rerun-scheduler.jsonl"),
        "--artifacts",
        str(tmp_path / "rerun-artifacts"),
        "--offline",
        "--approve",
    ]

    assert recipe_cli(
        [
            "run",
            recipe.id,
            "--input",
            "audience=finance api_key=recipe-rerun-secret-sentinel",
            "--file",
            f"document={original_file}",
            *run_options,
        ]
    ) == 0
    original = json.loads(capsys.readouterr().out)
    assert original["status"] == "completed"

    assert recipe_cli(
        [
            "rerun",
            recipe.id,
            original["run_id"],
            "--input",
            "audience=engineering",
            "--file",
            f"document={replacement_file}",
            *run_options,
        ]
    ) == 0
    rerun = json.loads(capsys.readouterr().out)
    assert rerun["status"] == "completed"
    assert rerun["run_id"] != original["run_id"]
    assert rerun["source_run_id"] == original["run_id"]

    assert recipe_cli(["show", recipe.id, "--store", str(store.root)]) == 0
    shown = json.loads(capsys.readouterr().out)
    history = {record["run_id"]: record for record in shown["history"]}
    assert set(history) == {original["run_id"], rerun["run_id"]}
    assert history[original["run_id"]]["inputs"] == {
        "audience": "finance api_key=[redacted]",
        "document": "Original source.",
    }
    assert history[rerun["run_id"]]["source_run_id"] == original["run_id"]
    assert history[rerun["run_id"]]["inputs"] == {
        "audience": "engineering",
        "document": "Replacement source.",
    }
    assert "recipe-rerun-secret-sentinel" not in json.dumps(shown)


def test_recipe_cli_saves_successful_folder_run_without_source_data(tmp_path, monkeypatch, capsys):
    data_dir, source_run = _folder_task_run(tmp_path, monkeypatch)
    document_id = source_run["documents"][0]["id"]
    store = TaskRecipeStore(tmp_path / "recipes")

    monkeypatch.setattr(
        "sys.argv",
        [
            "omniagent",
            "recipe",
            "save-from-run",
            source_run["run_id"],
            document_id,
            "--name",
            "Reusable report summary",
            "--description",
            "Summarize reports for a selected audience.",
            "--variable",
            "audience=finance",
            "--attachment",
            "document=Source document",
            "--data-dir",
            str(data_dir),
            "--store",
            str(store.root),
        ],
    )
    with pytest.raises(SystemExit) as result:
        omniagent_cli()
    assert result.value.code == 0

    saved = json.loads(capsys.readouterr().out)
    recipe = store.get(saved["id"])
    assert recipe.instruction_template == (
        "Summarize this report for {{audience}}.\n\n"
        "Source document:\n{{document}}"
    )
    assert [field.name for field in recipe.fields] == ["audience", "document"]
    assert store.run_history(recipe.id) == []

    definition_path = store.recipes_dir / f"{recipe.id}.json"
    definition = definition_path.read_text(encoding="utf-8")
    assert "CONFIDENTIAL SOURCE CONTENT" not in definition
    assert "private/report.txt" not in definition
    assert source_run["run_id"] not in json.dumps(store.run_history(recipe.id))

    replacement_path = tmp_path / "replacement.txt"
    replacement_path.write_text("A new confidential report.", encoding="utf-8")
    assert recipe_cli([
        "run",
        recipe.id,
        "--input",
        "audience=engineering",
        "--file",
        f"document={replacement_path}",
        "--offline",
        "--approve",
        "--store",
        str(store.root),
        "--trace",
        str(tmp_path / "recipe-trace.sqlite"),
        "--scheduler",
        str(tmp_path / "recipe-scheduler.jsonl"),
        "--artifacts",
        str(tmp_path / "recipe-artifacts"),
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    history = store.run_history(recipe.id)
    assert result["status"] == "completed"
    assert len(history) == 1
    assert history[0]["run_id"] == result["run_id"]
    assert result["run_id"] != source_run["run_id"]


def test_recipe_cli_rejects_unsuccessful_and_missing_folder_runs(
    tmp_path, monkeypatch,
):
    data_dir, source_run = _folder_task_run(tmp_path, monkeypatch, status="failed")
    store = TaskRecipeStore(tmp_path / "recipes")
    common_args = [
        "--name",
        "Invalid source",
        "--data-dir",
        str(data_dir),
        "--store",
        str(store.root),
    ]

    with pytest.raises(SystemExit, match="only a successful document"):
        recipe_cli([
            "save-from-run",
            source_run["run_id"],
            source_run["documents"][0]["id"],
            *common_args,
        ])
    with pytest.raises(SystemExit, match="not found"):
        recipe_cli(["save-from-run", "missing-run", "missing-document", *common_args])
    with pytest.raises(SystemExit):
        recipe_cli([
            "save-from-run",
            source_run["run_id"],
            "0" * 16,
            *common_args,
        ])

    assert store.list() == []
