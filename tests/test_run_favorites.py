from __future__ import annotations

import json

import pytest

from omniagent.folder_tasks.manager import FolderTaskManager


def test_favorite_defaults_and_persists_across_manager_reload(tmp_path, monkeypatch):
    import omniagent.folder_tasks.manager as manager_module

    def run_selected(documents, instruction, **kwargs):
        return {
            "documents": {
                document.document_id: {"status": "succeeded", "text": "done"}
                for document in documents
            }
        }

    monkeypatch.setattr(manager_module, "run_documents", run_selected)
    data_dir = tmp_path / "data"
    manager = FolderTaskManager(data_dir)
    run = manager.start_run("process files", [{"path": "a.txt", "content": "source"}])
    run_id = run["run_id"]

    assert run["favorite"] is False
    manager.set_run_favorite(run_id, True)
    assert manager.get_run(run_id)["favorite"] is True
    assert json.loads(
        (data_dir / "runs" / run_id / "state.json").read_text(encoding="utf-8")
    )["favorite"] is True

    # Wait for the worker before constructing a second manager.  Separate
    # manager instances do not share the in-process lock, and a live worker
    # could otherwise race the reload while both write state.tmp.
    manager.wait(run_id)

    reloaded = FolderTaskManager(data_dir)
    assert reloaded.get_run(run_id)["favorite"] is True
    assert reloaded.list_runs()[0]["favorite"] is True

    reloaded.set_run_favorite(run_id, False)
    assert json.loads(
        (data_dir / "runs" / run_id / "state.json").read_text(encoding="utf-8")
    )["favorite"] is False


def test_legacy_run_without_favorite_is_normalized_on_load(tmp_path):
    data_dir = tmp_path / "data"
    run_id = "0123456789abcdef"
    run_dir = data_dir / "runs" / run_id
    run_dir.mkdir(parents=True)
    state_path = run_dir / "state.json"
    state_path.write_text(
        json.dumps({
            "schema_version": 1,
            "run_id": run_id,
            "created_at": 1,
            "status": "completed",
            "documents": [],
            "inputs": [],
            "artifacts": [],
        }),
        encoding="utf-8",
    )

    manager = FolderTaskManager(data_dir)

    assert manager.get_run(run_id)["favorite"] is False
    assert json.loads(state_path.read_text(encoding="utf-8"))["favorite"] is False


def test_set_run_favorite_requires_boolean_and_existing_run(tmp_path):
    manager = FolderTaskManager(tmp_path / "data")

    with pytest.raises(KeyError):
        manager.set_run_favorite("0123456789abcdef", True)
    with pytest.raises(ValueError, match="favorite must be a boolean"):
        manager.set_run_favorite("0123456789abcdef", "true")
