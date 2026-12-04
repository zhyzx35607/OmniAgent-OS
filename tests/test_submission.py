from __future__ import annotations

from omniagent.artifact_store import ArtifactRef, FileArtifactStore
from omniagent.distributed_execution import EventLog
from omniagent.submission import submit_request
from omniagent.trace import EventLedger


def test_task_app_submission_requires_approval_then_schedules_and_stores_output(tmp_path):
    paths = {
        "trace_path": tmp_path / "runs.sqlite",
        "scheduler_path": tmp_path / "scheduler.jsonl",
        "artifacts_path": tmp_path / "artifacts",
        "settings": {"provider": "mock", "model": "offline"},
        "app_id": "summary",
    }

    pending = submit_request("Summarize the report: Alpha.", **paths)
    assert pending["status"] == "approval_required"
    assert EventLog(paths["scheduler_path"]).replay()["tasks"] == {}

    result = submit_request("Summarize the report: Beta.", approved=True, **paths)
    assert result["status"] == "completed"
    assert result["run_id"] != pending["run_id"]
    state = EventLog(paths["scheduler_path"]).replay()
    assert state["tasks"][result["run_id"]]["status"] == "completed"
    assert EventLedger(paths["trace_path"]).events(result["run_id"])[-1].kind == "run.completed"

    reference = ArtifactRef.from_dict(result["artifacts"][0])
    body = b"".join(FileArtifactStore(paths["artifacts_path"]).open(reference))
    assert body.decode() == result["output"]
    assert "Beta" in body.decode()
