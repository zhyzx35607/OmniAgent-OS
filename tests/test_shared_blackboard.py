"""Behavioral tests for shared blackboard concurrency and replay."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from omniagent.shared_blackboard import BlackboardConflict, SharedBlackboard


def test_compare_and_swap_filters_and_stable_replay(tmp_path):
    board = SharedBlackboard(tmp_path / "state.jsonl")
    first = board.publish("task-1", "answer", {"ok": True}, expected_revision=0,
                          agent_id="agent-a", source="run-1", timestamp="2026-01-01T00:00:00Z")
    assert first.revision == 1
    with pytest.raises(BlackboardConflict) as error:
        board.publish("task-1", "answer", "stale", expected_revision=0,
                      agent_id="agent-b", source="run-2", timestamp="2026-01-01T00:00:01Z")
    assert error.value.to_dict() == {
        "code": "revision_conflict", "key": "answer", "expected": 0, "actual": 1
    }
    board.publish("task-1", "answer", {"ok": False}, expected_revision=1,
                  agent_id="agent-b", source="run-2", timestamp="2026-01-01T00:00:02Z")
    board.publish("task-2", "answer", 42, expected_revision=0,
                  agent_id="agent-a", source="run-3", timestamp="2026-01-01T00:00:03Z")
    assert [item.revision for item in board.query(task_id="task-1", author="agent-b")] == [2]
    assert [item.task_id for item in board.query(key="answer", version=1)] == [
        "task-1", "task-2"
    ]
    exported = board.export()
    replayed = SharedBlackboard.import_stream(tmp_path / "copy.jsonl", exported)
    assert replayed.export() == exported
    assert [item.to_dict() for item in replayed.replay()] == [
        item.to_dict() for item in board.replay()
    ]


def test_concurrent_compare_and_swap_has_one_deterministic_winner(tmp_path):
    board = SharedBlackboard(tmp_path / "concurrent.jsonl")

    def writer(index):
        try:
            return board.publish("task", "shared", index, expected_revision=0,
                                 agent_id=f"agent-{index}", source=f"worker-{index}",
                                 timestamp="2026-01-01T00:00:00Z").agent_id
        except BlackboardConflict as conflict:
            return conflict.to_dict()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(writer, range(8)))
    assert sum(isinstance(result, str) for result in results) == 1
    conflicts = [result for result in results if isinstance(result, dict)]
    assert len(conflicts) == 7
    assert all(item == {"code": "revision_conflict", "key": "shared",
                        "expected": 0, "actual": 1} for item in conflicts)
    assert len(board.export().splitlines()) == 1


def test_import_rejects_corrupt_event_and_pagination_is_bounded(tmp_path):
    board = SharedBlackboard(tmp_path / "state.jsonl")
    board.publish("task", "key", 1, expected_revision=0, agent_id="agent", source="source")
    with pytest.raises(ValueError, match="limit"):
        board.query(limit=1001)
    damaged = board.export().replace(b'"value":1', b'"value":2')
    with pytest.raises(ValueError, match="hash"):
        SharedBlackboard.import_stream(tmp_path / "damaged.jsonl", damaged)


def test_query_rejects_invalid_filter_types_and_import_replaces_atomically(tmp_path):
    source = SharedBlackboard(tmp_path / "source.jsonl")
    source.publish("task", "key", 1, expected_revision=0, agent_id="agent", source="source")
    target = SharedBlackboard(tmp_path / "target.jsonl")
    target.publish("old", "key", 2, expected_revision=0, agent_id="agent", source="source")

    with pytest.raises(ValueError, match="version"):
        source.query(version=True)
    with pytest.raises(ValueError, match="offset"):
        source.query(offset="0")
    with pytest.raises(ValueError, match="author"):
        source.query(author=object())

    imported = SharedBlackboard.import_stream(target.path, source.export())
    assert imported.export() == source.export()
    assert [record.task_id for record in imported.replay()] == ["task"]
