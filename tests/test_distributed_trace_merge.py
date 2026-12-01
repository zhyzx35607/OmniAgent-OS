import json
import sys

import pytest

from omniagent.cli import main
from omniagent.distributed_tracing import TraceSegment, merge_segments


def segment(worker, sequence, *events):
    return TraceSegment("run", worker, sequence, tuple(events))


def event(event_id, span_id, timestamp, **extra):
    return {"event_id": event_id, "span_id": span_id, "timestamp_ns": timestamp,
            "kind": "work", **extra}


def test_merge_preserves_causality_across_clock_skew_and_reports_findings():
    segments = [
        segment("worker-a", 0, event("root", "root-span", 100)),
        segment("worker-b", 0, event("child", "child-span", 2, parent_span_id="root-span")),
        segment("worker-b", 2, event("duplicate", "child-span", 1),
                event("lost-parent", "orphan", 0, parent_span_id="absent")),
        segment("worker-c", 0, event("duplicate", "child-span", 1)),
    ]
    result = merge_segments(segments, late_window=2)
    assert [item["event_id"] for item in result.events] == [
        "root", "child", "duplicate", "lost-parent"
    ]
    codes = [item["code"] for item in result.diagnostics]
    assert "DUPLICATE_EVENT" in codes
    assert "LATE_SEGMENT_RECONCILED" in codes
    assert "UNRESOLVED_PARENT_SPAN" in codes


def test_cycle_and_segment_validation_are_explicit():
    result = merge_segments([
        segment("a", 0, event("one", "s1", 1, parent_event_id="two")),
        segment("b", 0, event("two", "s2", 2, parent_event_id="one")),
    ])
    assert result.diagnostics[0]["code"] == "CAUSALITY_CYCLE"
    with pytest.raises(ValueError, match="sequence"):
        TraceSegment("run", "worker", -1, ())


def test_cli_output_is_byte_stable_for_shuffled_segments(tmp_path, monkeypatch):
    rows = [
        {"schema_version": 1, "run_id": "run", "worker_id": "a", "sequence": 0,
         "events": [event("one", "s1", 90)]},
        {"schema_version": 1, "run_id": "run", "worker_id": "b", "sequence": 0,
         "events": [event("two", "s2", 1, parent_span_id="s1")]},
        {"schema_version": 1, "run_id": "run", "worker_id": "b", "sequence": 2,
         "events": [event("three", "s3", 0)]},
    ]
    outputs = []
    diagnostics = []
    for index, ordering in enumerate((rows, list(reversed(rows)))):
        source = tmp_path / f"segments-{index}.jsonl"
        source.write_text("\n".join(json.dumps(row) for row in ordering) + "\n")
        output = tmp_path / f"canonical-{index}.jsonl"
        findings = tmp_path / f"findings-{index}.json"
        monkeypatch.setattr(sys, "argv", ["omniagent", "trace-merge", str(source),
                                           "--output", str(output), "--diagnostics", str(findings)])
        main()
        outputs.append(output.read_bytes())
        finding_rows = json.loads(findings.read_text())["diagnostics"]
        diagnostics.append([item["code"] for item in finding_rows])
    assert outputs[0] == outputs[1]
    assert diagnostics[0] == diagnostics[1]
