import json
from pathlib import Path

import pytest

from omniagent.trace_causality import TraceEvent, reconstruct
from omniagent.trace_causality.cli import load_jsonl

FIXTURE = Path(__file__).parent / "data" / "trace_causality_multiworker_retry.jsonl"


def test_fixture_has_stable_order_retry_blocking_and_critical_path():
    with FIXTURE.open() as stream:
        events = load_jsonl(stream)
    result = reconstruct(events)
    assert [event.event_id for event in result.ordered_events] == [
        "a-start",
        "a-end",
        "b-start-1",
        "b-fail",
        "b-retry",
        "b-start-2",
        "b-end-2",
        "c-start",
        "c-end",
    ]
    assert result.critical_path_total == 13
    assert [
        (task.task_id, task.critical_path, task.blocked_time) for task in result.task_timings
    ] == [("a", 4, 0), ("b", 7, 2), ("c", 2, 0)]
    assert reconstruct(events).as_dict() == result.as_dict()


def test_cycle_orphan_and_timestamp_diagnostics_are_explicit():
    events = [
        TraceEvent("a", "r", "t", 1, "w", "start", 5, ("b",)),
        TraceEvent("b", "r", "t", 1, "w", "end", 4, ("a", "lost")),
    ]
    codes = {diagnostic.code for diagnostic in reconstruct(events).diagnostics}
    assert codes == {"cycle", "orphan_event", "timestamp_inconsistency"}


def test_jsonl_enforces_count_and_line_size_limits():
    row = json.dumps(TraceEvent("e", "r", "t", 1, "w", "start", 0).as_dict())
    with pytest.raises(ValueError, match="exceeds 0 events"):
        load_jsonl(__import__("io").StringIO(row + "\n"), max_events=0)
    with pytest.raises(ValueError, match="exceeds"):
        load_jsonl(__import__("io").StringIO(row + "\n"), max_payload_bytes=3)
