import json
from pathlib import Path

import pytest

from omniagent.trace_causality.core import Event, load_jsonl, reconstruct


def test_multiworker_retry_fixture_order_and_metrics():
    lines = Path("tests/data/trace_causality_multiworker_retry.jsonl").read_text().splitlines()
    result = reconstruct(load_jsonl(lines))
    assert [event.event_id for event in result.ordered_events] == [
        "a-start", "a-end", "b-start-1", "b-fail", "b-retry", "b-start-2",
        "b-end-2", "c-start", "c-end",
    ]
    assert result.critical_path_total == 13
    assert result.blocked_time == {"b": 2}
    assert not result.diagnostics


def test_orphan_cycle_and_timestamp_diagnostics_are_explicit():
    raw = [
        {"event_id":"a", "run_id":"r", "task_id":"t", "attempt":1,"worker_id":"w",
         "kind":"start","timestamp":3,"parent_ids":["b","missing"]},
        {"event_id":"b", "run_id":"r", "task_id":"t", "attempt":1,"worker_id":"w",
         "kind":"end","timestamp":2,"parent_ids":["a"]},
    ]
    result = reconstruct([Event.from_dict(x) for x in raw])
    codes = {item.code for item in result.diagnostics}
    assert {"orphan_event", "cycle", "timestamp_inconsistency"} <= codes


def test_event_and_payload_limits():
    line = json.dumps({"event_id":"e","run_id":"r","task_id":"t","attempt":1,
                       "worker_id":"w","kind":"tool","timestamp":1,"payload":"big"})
    with pytest.raises(ValueError, match="payload_size_exceeded"):
        load_jsonl([line], max_payload_bytes=2)
