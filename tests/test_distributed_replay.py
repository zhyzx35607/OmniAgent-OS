import json

import pytest

from omniagent.distributed.replay import replay_jsonl


def test_jsonl_replay_fences_expired_worker_and_is_deterministic(tmp_path):
    records = [
        {"version": 1, "kind": "task.submitted", "task_id": "t", "worker_id": None,
         "timestamp": 0, "payload": {"idempotency_key": "k"}},
        {"version": 1, "kind": "lease.claimed", "task_id": "t", "worker_id": "a",
         "timestamp": 1, "payload": {"attempt": 1, "fence": 1, "expires_at": 3}},
        {"version": 1, "kind": "lease.expired", "task_id": "t", "worker_id": "a",
         "timestamp": 3, "payload": {"fence": 1}},
        {"version": 1, "kind": "lease.claimed", "task_id": "t", "worker_id": "b",
         "timestamp": 4, "payload": {"attempt": 2, "fence": 2, "expires_at": 8}},
        {"version": 1, "kind": "result.submitted", "task_id": "t", "worker_id": "b",
         "timestamp": 5, "payload": {"fence": 2, "result": 42}},
        {"version": 1, "kind": "result.submitted", "task_id": "t", "worker_id": "b",
         "timestamp": 6, "payload": {"fence": 2, "result": 42}},
        {"version": 1, "kind": "result.submitted", "task_id": "t", "worker_id": "a",
         "timestamp": 6, "payload": {"fence": 1, "result": 41}},
    ]
    path = tmp_path / "workers.jsonl"
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    result = replay_jsonl(path)
    assert result == replay_jsonl(path)
    assert result["tasks"]["t"]["result"] == 42
    assert result["tasks"]["t"]["attempt"] == 2
    assert result["stale_commit_rejections"] == 1


def test_jsonl_replay_rejects_non_monotonic_fence(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text(json.dumps({"version": 1, "kind": "lease.claimed", "task_id": "t",
                                "worker_id": "a", "timestamp": 1,
                                "payload": {"attempt": 1, "fence": 0, "expires_at": 2}}))
    with pytest.raises(ValueError, match="invalid lease claim"):
        replay_jsonl(path)
