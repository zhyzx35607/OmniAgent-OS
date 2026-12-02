"""High-signal behavior tests for tool-effect provenance replay."""

from __future__ import annotations

import pytest

from omniagent.tool_provenance import (
    DecisionRecord,
    EffectRecord,
    InvocationRecord,
    ObservationRecord,
    ProvenanceLedger,
    export_jsonl,
    import_jsonl,
    stable_id,
)


def test_effect_ancestry_and_replay_export_are_deterministic(tmp_path):
    streams = []
    for _ in range(2):
        ledger = ProvenanceLedger("run-1", tmp_path / f"{len(streams)}.jsonl")
        decision = ledger.add_decision("decide", 1, payload={"basis": "weather"})
        invocation = ledger.add_invocation(
            "call", 2, parents=[decision.record_id], payload={"tool": "forecast"}
        )
        observation = ledger.add_observation(
            "return", 3, parents=[invocation.record_id], payload={"rain": True}
        )
        effect = ledger.add_effect(
            "commit",
            4,
            parents=[decision.record_id, observation.record_id],
            payload={"action": "cancel"},
        )
        ancestry = ledger.ancestry(effect.record_id)
        assert [type(record) for record in ancestry] == [
            DecisionRecord,
            InvocationRecord,
            ObservationRecord,
            EffectRecord,
        ]
        streams.append(ledger.export_jsonl())
    assert streams[0] == streams[1]
    records, errors = import_jsonl(streams[0])
    assert errors == []
    assert export_jsonl(records) == streams[0]


def test_import_reports_missing_parents_cycles_and_duplicate_ids():
    records = [
        EffectRecord("effect", "run", 3, ("missing", "a")),
        DecisionRecord("a", "run", 1, ("b",)),
        InvocationRecord("b", "run", 2, ("a",)),
        ObservationRecord("a", "run", 4),
    ]
    replay, diagnostics = import_jsonl(export_jsonl(records))
    assert len(replay) == 4
    assert any("missing parent missing" in item for item in diagnostics)
    assert any("parent cycle detected" in item for item in diagnostics)
    assert any("duplicate record identifier a" in item for item in diagnostics)


def test_cycle_on_secondary_parent_branch_is_detected():
    records = [
        EffectRecord("effect", "run", 4, ("root",)),
        DecisionRecord("root", "run", 1, ("left", "right")),
        InvocationRecord("left", "run", 2),
        ObservationRecord("right", "run", 3, ("loop",)),
        DecisionRecord("loop", "run", 2, ("right",)),
    ]
    _, diagnostics = import_jsonl(export_jsonl(records))
    assert any("parent cycle detected" in item for item in diagnostics)


def test_append_and_record_bounds_reject_invalid_or_oversized_data():
    ledger = ProvenanceLedger("run")
    with pytest.raises(ValueError, match="missing parent"):
        ledger.add_effect("effect", 1, parents=["absent"])
    with pytest.raises(ValueError, match="exceeds"):
        DecisionRecord(
            stable_id("run", "decision", "large"), "run", 1, payload={"large": "x" * 9000}
        )
    valid = ProvenanceLedger("run")
    valid.add_decision("d", 1)
    data = valid.export_jsonl()
    assert import_jsonl(data, max_bytes=len(data) - 1)[1] == [
        f"input exceeds configured {len(data) - 1}-byte limit"
    ]
    assert import_jsonl(data, max_records=0)[1] == ["input exceeds configured 0-record limit"]
    malformed = b'{"record_type":"decision","record_id":"d","run_id":"run","timestamp_ns":true}\n'
    assert "timestamp_ns" in import_jsonl(malformed)[1][0]
