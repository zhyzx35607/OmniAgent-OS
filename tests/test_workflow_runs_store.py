from __future__ import annotations

import json
import math

import pytest

from omniagent.workflow_runs import WorkflowRunStore


def test_workflow_run_store_round_trips_steps_and_lifecycle_metadata(tmp_path):
    store = WorkflowRunStore(tmp_path / "workflow-runs")
    record = {
        "workflow_id": "summarize",
        "run_id": "run-001",
        "status": "failed",
        "inputs": {"document": "source text"},
        "steps": [
            {
                "step_id": "extract",
                "status": "failed",
                "input": {"document": "source text"},
                "parameters": {"format": "bullets"},
                "output": None,
                "error": "provider unavailable",
            }
        ],
    }

    saved = store.save(record)
    reopened = WorkflowRunStore(tmp_path / "workflow-runs").get("summarize", "run-001")

    assert reopened["steps"] == record["steps"]
    assert reopened["input_summary"] == record["inputs"]
    assert reopened["output_summary"] == {}
    assert saved["created_at"]
    assert saved["started_at"]
    assert saved["completed_at"]
    assert saved["updated_at"]


def test_workflow_run_list_is_scoped_and_can_filter_status(tmp_path):
    store = WorkflowRunStore(tmp_path)
    store.save({
        "workflow_id": "alpha",
        "run_id": "failed-run",
        "status": "failed",
        "inputs": {"query": "first"},
        "steps": [{"step_id": "search", "status": "failed", "error": "timeout"}],
    })
    completed = store.save({
        "workflow_id": "alpha",
        "run_id": "done-run",
        "status": "succeeded",
        "outputs": {"answer": "result"},
        "steps": [{"step_id": "answer", "status": "succeeded", "output": "result"}],
    })
    store.save({"workflow_id": "beta", "run_id": "other-run", "status": "failed"})

    assert [row["run_id"] for row in store.list("alpha", status="failed")] == ["failed-run"]
    assert {row["run_id"] for row in store.list("alpha")} == {"failed-run", "done-run"}
    assert store.list("alpha", status="succeeded")[0]["output_summary"] == {"answer": "result"}
    assert completed["output_summary"] == {"answer": "result"}
    assert store.list("missing") == []


def test_workflow_run_store_preserves_created_timestamp_and_updates_lifecycle(tmp_path):
    store = WorkflowRunStore(tmp_path)
    initial = store.save({
        "workflow_id": "alpha",
        "run_id": "run-1",
        "status": "running",
        "started_at": "2026-05-01T10:00:00Z",
    })
    updated = store.save({
        "workflow_id": "alpha",
        "run_id": "run-1",
        "status": "completed",
        "steps": [{"step_id": "done", "status": "succeeded", "output": "ok"}],
    })

    assert updated["created_at"] == initial["created_at"]
    assert updated["started_at"] == initial["started_at"]
    assert updated["completed_at"]
    assert updated["updated_at"] >= initial["updated_at"]
    assert updated["output_summary"] == {"done": "ok"}


def test_workflow_run_store_rejects_unsafe_ids_and_non_finite_json(tmp_path):
    store = WorkflowRunStore(tmp_path)

    with pytest.raises(ValueError, match="workflow_id"):
        store.save({"workflow_id": "../alpha", "run_id": "run-1", "status": "failed"})
    with pytest.raises(ValueError, match="run_id"):
        store.get("alpha", "../run-1")
    with pytest.raises(ValueError, match="finite JSON"):
        store.save({
            "workflow_id": "alpha",
            "run_id": "run-1",
            "status": "failed",
            "output": math.nan,
        })


def test_workflow_run_list_tolerates_malformed_timestamps(tmp_path):
    store = WorkflowRunStore(tmp_path)
    store.save({
        "workflow_id": "alpha",
        "run_id": "with-time",
        "status": "completed",
        "started_at": "2026-05-01T10:00:00Z",
    })
    malformed = store.save({
        "workflow_id": "alpha",
        "run_id": "without-time",
        "status": "failed",
    })
    malformed["started_at"] = 123
    (tmp_path / "alpha" / "without-time.json").write_text(
        json.dumps(malformed), encoding="utf-8"
    )

    assert [record["run_id"] for record in store.list("alpha")] == [
        "with-time",
        "without-time",
    ]
