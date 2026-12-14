import json

import pytest

from omniagent.run_replay.runner import create_run
from omniagent.run_to_workflow.service import RunWorkflowService


def _create_saved_run(service, tmp_path):
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(
        json.dumps({
            "schema_version": 1,
            "id": "favorite-test",
            "tasks": [{
                "id": "copy",
                "payload": {"operation": "copy", "input": "done"},
            }],
        }),
        encoding="utf-8",
    )
    return create_run(
        workflow_path,
        runs=service.runs,
        artifacts=service.artifacts,
    )


def test_favorite_defaults_filters_and_persists_across_service_reload(tmp_path):
    root = tmp_path / "workspace"
    service = RunWorkflowService(root)
    run = _create_saved_run(service, tmp_path)

    assert service.detail(run["run_id"])["favorite"] is False
    assert service.list_runs()[0]["favorite"] is False
    assert service.list_runs(favorite=False)[0]["run_id"] == run["run_id"]
    assert service.list_runs(favorite=True) == []

    updated = service.set_favorite(run["run_id"], True)
    assert updated["favorite"] is True
    assert service.list_runs(favorite=True)[0]["run_id"] == run["run_id"]
    assert json.loads(
        (root / "run-replay-favorites" / f"{run['run_id']}.json").read_text(
            encoding="utf-8"
        )
    ) == {"favorite": True}

    reloaded = RunWorkflowService(root)
    assert reloaded.detail(run["run_id"])["favorite"] is True
    assert reloaded.list_runs(favorite=True)[0]["run_id"] == run["run_id"]

    reloaded.set_favorite(run["run_id"], False)
    assert reloaded.detail(run["run_id"])["favorite"] is False


def test_favorite_is_added_to_live_progress_and_filterable(tmp_path):
    service = RunWorkflowService(tmp_path / "workspace")
    run_id = "0123456789abcdef0123456789abcdef"
    service._write_progress(run_id, {
        "run_id": run_id,
        "workflow": {"id": "live-workflow", "tasks": []},
        "status": "running",
        "steps": [],
    })

    assert service.progress(run_id)["favorite"] is False
    assert service.set_favorite(run_id, True)["favorite"] is True
    assert service.progress(run_id)["favorite"] is True
    assert service.list_runs(favorite=True)[0]["run_id"] == run_id


def test_set_favorite_and_filter_validate_inputs(tmp_path):
    service = RunWorkflowService(tmp_path / "workspace")
    with pytest.raises(KeyError):
        service.set_favorite("0123456789abcdef0123456789abcdef", True)
    with pytest.raises(ValueError, match="favorite must be a boolean"):
        service.set_favorite("0123456789abcdef0123456789abcdef", "true")
    with pytest.raises(ValueError, match="favorite must be a boolean"):
        service.list_runs(favorite="true")
