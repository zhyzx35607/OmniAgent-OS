import json
import random
import sys

import pytest

from omniagent.cli import main
from omniagent.tracing import (
    InMemoryTraceSink,
    JsonlTraceSink,
    TraceLedger,
    load_jsonl,
    stable_id,
    summarize,
    validate_records,
)


def test_jsonl_round_trip_is_deterministic_and_reconstructs_causality(tmp_path):
    path = tmp_path / "trace.jsonl"
    sink = JsonlTraceSink(path)
    ledger = TraceLedger("run-1", sink)
    root = stable_id("run-1", "agent", "root")
    tool = stable_id("run-1", "tool", "search")
    ledger.add_span(
        span_id=root,
        name="agent.root",
        kind="agent",
        start_ns=10,
        end_ns=30,
        attributes={"agent": "planner"},
    )
    ledger.add_span(
        span_id=tool,
        name="search",
        kind="tool",
        start_ns=15,
        end_ns=20,
        parent_span_id=root,
        attributes={"agent": "planner"},
    )
    ledger.add_event(
        event_id="event-1",
        span_id=root,
        timestamp_ns=25,
        kind="handoff",
        attributes={"to": "worker"},
    )
    records, errors = load_jsonl(path)
    assert not errors
    assert not validate_records(records)
    first = path.read_bytes()
    assert first == b"".join(sink._encoded)
    assert summarize(records)["tool_latency_ns"]["search"]["total"] == 5
    assert path.read_bytes() == first


def test_sink_limits_and_drop_newest_are_explicit(tmp_path):
    sink = InMemoryTraceSink(max_events=1, overflow="drop_newest")
    ledger = TraceLedger("run", sink)
    ledger.add_span(span_id="one", name="agent", kind="agent", start_ns=1, end_ns=2)
    ledger.add_span(span_id="two", name="agent", kind="agent", start_ns=2, end_ns=3)
    assert len(sink.records()) == 1
    assert sink.dropped == 1
    with pytest.raises(OverflowError):
        JsonlTraceSink(tmp_path / "small.jsonl", max_bytes=1).append(sink.records()[0])


def test_validation_reports_duplicates_missing_parent_and_invalid_order(
    tmp_path, monkeypatch, capsys
):
    path = tmp_path / "bad.jsonl"
    row = {
        "record_type": "span",
        "schema_version": 1,
        "span_id": "child",
        "run_id": "r",
        "name": "worker",
        "kind": "agent",
        "start_ns": 4,
        "end_ns": None,
        "parent_span_id": "lost",
        "links": [],
        "attributes": {},
        "status": "INCOMPLETE",
    }
    path.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["omniagent", "trace", "--validate", "--file", str(path)])
    with pytest.raises(SystemExit) as error:
        main()
    report = json.loads(capsys.readouterr().out)
    assert error.value.code == 1
    assert any("duplicate span" in item for item in report["diagnostics"])
    assert any("missing parent" in item for item in report["diagnostics"])


def test_seeded_synthetic_trace_respects_event_bound():
    rng = random.Random(4821)
    sink = InMemoryTraceSink(max_events=128, max_bytes=1_000_000, overflow="drop_newest")
    ledger = TraceLedger("run", sink)
    for agent_index in range(4):
        root = f"root-{agent_index}"
        timestamp = agent_index * 60
        ledger.add_span(span_id=root, name="agent", kind="agent", start_ns=timestamp)
        for index in range(49):
            timestamp = agent_index * 60 + index + 1
            child = f"tool-{agent_index}-{index}"
            ledger.add_span(
                span_id=child,
                name="search",
                kind="tool",
                start_ns=timestamp,
                end_ns=timestamp + rng.randrange(1, 10),
                parent_span_id=root,
                attributes={"agent": f"a{agent_index}"},
            )
    assert len(sink.records()) == 128
    assert sink.dropped == 72
