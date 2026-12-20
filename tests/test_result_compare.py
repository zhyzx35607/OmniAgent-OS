from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.result_compare import ComparisonStore
from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore
from omniagent.trace import EventLedger


def _snapshot_runs(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted((root / "runs").rglob("*"))
        if path.is_file()
    }


def save_run(root: Path, run_id: str, artifacts: dict[str, tuple[bytes, str] | None]) -> None:
    run_dir = root / "runs" / run_id
    (run_dir / "artifacts").mkdir(parents=True)
    (run_dir / "instruction.txt").write_text(f"Make deliverables for {run_id}.", encoding="utf-8")
    entries = []
    for path, value in artifacts.items():
        content, media_type = value if value is not None else (b"unused", "text/plain")
        identity = hashlib.sha256(path.encode() + b"\0" + content).hexdigest()[:16]
        entry = {
            "id": identity,
            "path": path,
            "media_type": media_type,
            "size": len(content),
            "status": "completed",
        }
        entries.append(entry)
        if value is not None:
            (run_dir / "artifacts" / f"{identity}.blob").write_bytes(content)
    state = {
        "schema_version": 1,
        "run_id": run_id,
        "status": "completed",
        "file_task": True,
        "execution": "agent",
        "inputs": [],
        "documents": [],
        "artifacts": entries,
    }
    (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")


def test_path_matching_text_diff_images_and_persisted_choice(tmp_path):
    left_id, right_id = "1" * 16, "2" * 16
    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)">'
        b"<script>alert(2)</script><circle r=\"4\"/></svg>"
    )
    save_run(
        tmp_path,
        left_id,
        {
            "shared/brief.txt": (b"old line\n", "text/plain"),
            "removed.bin": (b"\x00\x01", "application/octet-stream"),
            "missing.txt": None,
            "mark.svg": (svg, "image/svg+xml"),
        },
    )
    save_run(
        tmp_path,
        right_id,
        {
            "shared/brief.txt": (b"new line\n", "text/plain"),
            "added.txt": (b"new file\n", "text/plain"),
            "mark.svg": (svg, "image/svg+xml"),
        },
    )
    manager = FolderTaskManager(tmp_path)
    store = ComparisonStore(tmp_path, manager)
    comparison = store.create(left_id, right_id)
    artifacts = {item["path"]: item for item in comparison["artifacts"]}

    assert artifacts["shared/brief.txt"]["status"] == "changed"
    assert artifacts["shared/brief.txt"]["diff"] == (
        "--- left/shared/brief.txt\n"
        "+++ right/shared/brief.txt\n"
        "@@ -1 +1 @@\n"
        "-old line\n"
        "+new line\n"
    )
    assert artifacts["added.txt"]["status"] == "added"
    assert artifacts["removed.bin"]["status"] == "removed"
    assert artifacts["missing.txt"]["status"] == "missing"
    image_url = artifacts["mark.svg"]["left"]["data_url"]
    svg_preview = base64.b64decode(image_url.split(",", 1)[1]).decode()
    assert "<script" not in svg_preview
    assert "onload" not in svg_preview
    assert artifacts["mark.svg"]["status"] == "unchanged"

    store.update(comparison["id"], notes="Keep the cleaner copy.", preferred_run_id=right_id)
    assert store.list_comparisons()[0]["preferred_run_id"] == right_id
    reopened = ComparisonStore(tmp_path, FolderTaskManager(tmp_path))
    assert reopened.create(left_id, right_id)["notes"] == "Keep the cleaner copy."
    assert reopened.get(comparison["id"])["preferred_run_id"] == right_id

    reversed_comparison = reopened.create(right_id, left_id)
    reversed_artifacts = {item["path"]: item for item in reversed_comparison["artifacts"]}
    assert reversed_comparison["left"]["run_id"] == right_id
    assert reversed_comparison["right"]["run_id"] == left_id
    assert reversed_artifacts["added.txt"]["status"] == "removed"
    assert reversed_artifacts["removed.bin"]["status"] == "added"
    assert reversed_artifacts["shared/brief.txt"]["diff"] == (
        "--- left/shared/brief.txt\n"
        "+++ right/shared/brief.txt\n"
        "@@ -1 +1 @@\n"
        "-new line\n"
        "+old line\n"
    )


def test_binary_artifacts_are_downloadable_without_inline_text(tmp_path):
    left_id, right_id = "3" * 16, "4" * 16
    save_run(tmp_path, left_id, {"archive.bin": (b"\x00\xffpayload", "application/octet-stream")})
    save_run(tmp_path, right_id, {"archive.bin": (b"\x00\x00payload", "application/octet-stream")})
    result = ComparisonStore(tmp_path).create(left_id, right_id)
    artifact = result["artifacts"][0]

    assert artifact["status"] == "changed"
    assert artifact["kind"] == "binary"
    assert artifact["left"]["download_url"].endswith("/download")
    assert "text" not in artifact["left"]
    assert "data_url" not in artifact["left"]


@pytest.mark.parametrize(
    ("left_text", "right_text", "hunk"),
    [
        ("old", "new", "@@ -1 +1 @@\n-old\n\\ No newline at end of file\n"
         "+new\n\\ No newline at end of file\n"),
        ("same", "same\n", "@@ -1 +1 @@\n-same\n\\ No newline at end of file\n+same\n"),
        ("same\n", "same", "@@ -1 +1 @@\n-same\n+same\n\\ No newline at end of file\n"),
        ("", "added", "@@ -0,0 +1 @@\n+added\n\\ No newline at end of file\n"),
        ("removed", "", "@@ -1 +0,0 @@\n-removed\n\\ No newline at end of file\n"),
        ("same", "same", None),
    ],
)
def test_output_and_artifact_diffs_preserve_missing_final_newlines(
    tmp_path, left_text, right_text, hunk
):
    run_ids = ("5" * 16, "6" * 16)
    for run_id, text in zip(run_ids, (left_text, right_text), strict=True):
        save_run(tmp_path, run_id, {"result.txt": (text.encode(), "text/plain")})
    before = _snapshot_runs(tmp_path)

    comparison = ComparisonStore(tmp_path).create(*run_ids)
    artifact = comparison["artifacts"][0]
    for path, actual in (("output", comparison["summary_diff"]), ("result.txt", artifact["diff"])):
        expected = f"--- left/{path}\n+++ right/{path}\n{hunk}" if hunk else None
        assert actual == expected
    assert comparison["summary_status"] == artifact["status"] == (
        "changed" if hunk else "unchanged"
    )
    assert _snapshot_runs(tmp_path) == before


@pytest.mark.parametrize("escape", ["parent", "absolute", "symlink"])
def test_comparison_does_not_read_inputs_or_artifacts_outside_saved_directories(tmp_path, escape):
    left_id, right_id = "5" * 16, "6" * 16
    outside = tmp_path / "outside.txt"
    outside.write_text("outside workspace content must not be exposed", encoding="utf-8")
    save_run(tmp_path, left_id, {"result.txt": (b"original", "text/plain")})
    save_run(tmp_path, right_id, {})
    run_dir = tmp_path / "runs" / left_id
    inputs = run_dir / "inputs"
    inputs.mkdir()
    state_path = run_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    input_path = {"parent": "../../../outside.txt", "absolute": str(outside),
                  "symlink": "request.txt"}[escape]
    if escape == "symlink":
        (inputs / input_path).symlink_to(outside)
    state["inputs"] = [{"path": input_path, "media_type": "text/plain"}]
    blob = run_dir / "artifacts" / f"{state['artifacts'][0]['id']}.blob"
    blob.unlink()
    blob.symlink_to(outside)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    before = _snapshot_runs(tmp_path)
    outside_before = (outside.read_bytes(), outside.stat().st_mtime_ns)

    store = ComparisonStore(tmp_path)
    comparison = store.create(left_id, right_id)
    assert comparison["left"]["inputs"][0]["missing"] is True
    assert comparison["artifacts"][0]["status"] == "missing"
    assert "text" not in comparison["artifacts"][0]["left"]
    assert outside.read_text(encoding="utf-8") not in json.dumps(
        [comparison, store.list_runs(), store.get(comparison["id"])], ensure_ascii=False
    )
    assert _snapshot_runs(tmp_path) == before
    assert (outside.read_bytes(), outside.stat().st_mtime_ns) == outside_before


def test_comparison_includes_input_and_output_text_diffs(tmp_path):
    run_ids = ("8" * 16, "9" * 16)
    for run_id, input_text, output_text in zip(
        run_ids,
        ("old request\n", "new request\n"),
        ("old result\n", "new result\n"),
        strict=True,
    ):
        save_run(tmp_path, run_id, {"result.txt": (output_text.encode(), "text/plain")})
        run_dir = tmp_path / "runs" / run_id
        state_path = run_dir / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        input_dir = run_dir / "inputs"
        input_dir.mkdir()
        values = {
            "request.txt": (input_text.encode(), "text/plain"),
            "archive.bin": (
                b"old binary" if run_id == run_ids[0] else b"new binary",
                "application/octet-stream",
            ),
            "missing.txt": (
                b"present" if run_id == run_ids[0] else None,
                "text/plain",
            ),
        }
        state["inputs"] = []
        for path, (content, media_type) in values.items():
            if content is not None:
                (input_dir / path).write_bytes(content)
            state["inputs"].append(
                {
                    "id": hashlib.sha256(path.encode()).hexdigest()[:16],
                    "path": path,
                    "media_type": media_type,
                    "size": len(content) if content is not None else None,
                }
            )
        state_path.write_text(json.dumps(state), encoding="utf-8")

    comparison = ComparisonStore(tmp_path).create(*run_ids)

    input_diff = next(
        item for item in comparison["input_diffs"] if item["path"] == "request.txt"
    )
    assert input_diff["path"] == "request.txt"
    assert input_diff["status"] == "changed"
    assert "-old request" in input_diff["diff"]
    assert "+new request" in input_diff["diff"]
    binary_diff = next(
        item for item in comparison["input_diffs"] if item["path"] == "archive.bin"
    )
    assert binary_diff["status"] == "changed"
    assert binary_diff["diff"] is None
    missing_diff = next(
        item for item in comparison["input_diffs"] if item["path"] == "missing.txt"
    )
    assert missing_diff["status"] == "missing"
    assert comparison["summary_status"] == "changed"
    assert "-old result" in comparison["summary_diff"]
    assert "+new result" in comparison["summary_diff"]


@pytest.mark.parametrize("provided_manager", [False, True])
def test_saved_document_run_reads_legacy_and_active_history_without_side_effects(
    tmp_path, monkeypatch, provided_manager
):
    manager = FolderTaskManager(tmp_path)
    run_id, document_id = "5" * 16, "6" * 16
    run_dir = tmp_path / "runs" / run_id
    (run_dir / "sources").mkdir(parents=True)
    (run_dir / "results").mkdir()
    (run_dir / "instruction.txt").write_text("Rewrite the draft.", encoding="utf-8")
    (run_dir / "sources" / f"{document_id}.txt").write_text("Original draft", encoding="utf-8")
    (run_dir / "results" / f"{document_id}.md").write_text("Finished draft", encoding="utf-8")
    state = {
        "schema_version": 1,
        "run_id": run_id,
        "status": "completed",
        "execution": "agent",
        "inputs": [],
        "artifacts": [],
        "metrics": {"elapsed_seconds": 1.25},
        "documents": [
            {
                "id": document_id,
                "path": "notes/draft.txt",
                "status": "succeeded",
                "result_file": f"{document_id}.md",
                "clarification_ids": [],
            }
        ],
    }
    (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    right_id = "7" * 16
    save_run(tmp_path, right_id, {})

    active_ids = []
    for index, status in enumerate(
        ("queued", "running", "paused", "cancelling", "awaiting_answer", "awaiting_approval")
    ):
        active_id = f"{index:016x}"
        save_run(tmp_path, active_id, {})
        state_path = tmp_path / "runs" / active_id / "state.json"
        active_state = json.loads(state_path.read_text(encoding="utf-8"))
        active_state["status"] = status
        state_path.write_text(json.dumps(active_state), encoding="utf-8")
        active_ids.append(active_id)
    saved_runs = _snapshot_runs(tmp_path)

    def unexpected_manager_read(*args, **kwargs):
        raise AssertionError("comparison must not reconcile or execute saved runs")

    for method in ("get_run", "result_text", "_reconcile_approvals", "_launch"):
        monkeypatch.setattr(FolderTaskManager, method, unexpected_manager_read)

    store = ComparisonStore(tmp_path, manager if provided_manager else None)
    assert _snapshot_runs(tmp_path) == saved_runs
    assert {item["run_id"] for item in store.list_runs()} == {run_id, right_id}
    comparison = store.create(run_id, right_id)
    run = comparison["left"]
    assert run["instruction"] == "Rewrite the draft."
    assert run["inputs"][0]["text"] == "Original draft"
    assert run["metrics"] == {"elapsed_seconds": 1.25}
    assert run["summary"] == "Finished draft"
    assert run["artifacts"][0]["path"] == "results/notes/draft.txt.result.md"
    assert run["artifacts"][0]["text"] == "Finished draft"
    assert store.get(comparison["id"])["left"] == run
    for active_id in active_ids:
        with pytest.raises(ValueError, match="finished"):
            store.create(run_id, active_id)
    assert _snapshot_runs(tmp_path) == saved_runs


def test_recipe_instructions_use_saved_requests_after_template_changes(tmp_path):
    recipe = TaskRecipe.create(
        name="Summarize",
        instruction_template="Summarize {{document}}.",
        fields=[RecipeField("document", "Text file", kind="attachment")],
    )
    recipes = TaskRecipeStore(tmp_path / "task-recipes")
    recipes.save(recipe)
    ledger = EventLedger(tmp_path / "task-recipe-traces.sqlite")
    requests = {}
    for run_id, document in (("a" * 16, "first draft"), ("b" * 16, "second draft")):
        inputs = {"document": document}
        requests[run_id] = recipe.render(inputs)
        recipes.record_run(
            recipe.id, {"run_id": run_id, "status": "completed", "inputs": inputs}
        )
        ledger.append(run_id, "run.submitted", 100.0, {"request": requests[run_id]})
        ledger.append(run_id, "run.completed", 101.0, {"artifacts": []})

    recipes.save(replace(recipe, instruction_template="Edited request: {{document}}"))
    store = ComparisonStore(tmp_path)
    assert {item["run_id"]: item["instruction"] for item in store.list_runs()} == requests
    comparison = store.create(*requests)
    assert comparison["left"]["instruction"] == requests[comparison["left"]["run_id"]]
    assert comparison["right"]["instruction"] == requests[comparison["right"]["run_id"]]

    recipes.save(replace(recipe, instruction_template="Another edit: {{document}}"))
    reopened = ComparisonStore(tmp_path).get(comparison["id"])
    assert reopened["left"]["instruction"] == comparison["left"]["instruction"]
    assert reopened["right"]["instruction"] == comparison["right"]["instruction"]
