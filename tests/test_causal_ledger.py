import json

import pytest

from omniagent.causal_ledger import (
    CausalLedger,
    CausalReference,
    Event,
    EventKind,
    import_jsonl,
)
from omniagent.causal_ledger.cli import main


def history():
    root = Event.create("run-1", "orchestrator", "orchestrator", 1,
                        EventKind.RUN_STARTED)
    agent = Event.create("run-1", "agent-a", "agent", 1, EventKind.AGENT_STARTED,
                         (root.event_id,))
    tool = Event.create("run-1", "tool-a", "tool", 1, EventKind.TOOL_STARTED,
                        (agent.event_id,))
    tool_done = Event.create("run-1", "tool-a", "tool", 2, EventKind.TOOL_FINISHED,
                             (tool.event_id,))
    agent_done = Event.create("run-1", "agent-a", "agent", 2, EventKind.AGENT_FINISHED,
                              (agent.event_id, tool_done.event_id))
    return [root, agent, tool, tool_done, agent_done]


def test_deterministic_identity_merge_order_and_timeline():
    events = history()
    reordered_parents = Event.create(
        "run-1", "agent-a", "agent", 2, EventKind.AGENT_FINISHED,
        (events[3].event_id, events[1].event_id))
    assert reordered_parents.event_id == events[-1].event_id
    ledger = CausalLedger(reversed(events))
    assert ledger.merge(events) == len(events)
    assert [event.event_id for event in ledger.causal_order("run-1")] == [
        event.event_id for event in events
    ]
    assert list(ledger.timeline("run-1")) == ["agent-a", "orchestrator", "tool-a"]
    assert ledger.export_jsonl() == CausalLedger(events).export_jsonl()
    assert not ledger.validate()
    assert ledger.append(events[0]) is False


def test_import_reports_repeatable_malformed_history_diagnostics(tmp_path, capsys):
    events = history()
    malformed = {
        "schema_version": 1, "event_id": "0" * 64, "run_id": "run-1",
        "actor_id": "agent-b", "actor_type": "agent", "sequence": 2,
        "kind": "agent_finished", "parents": ["f" * 64], "payload": {},
    }
    malformed["event_id"] = Event.identity(
        malformed["run_id"], malformed["actor_id"], malformed["actor_type"],
        malformed["sequence"], EventKind.AGENT_FINISHED,
        (Event.create("run-1", "ghost", "tool", 1, EventKind.TOOL_STARTED).event_id,),
        malformed["payload"])
    malformed["parents"] = [Event.create(
        "run-1", "ghost", "tool", 1, EventKind.TOOL_STARTED).event_id]
    raw = b"".join(json.dumps(event.to_dict(), sort_keys=True, separators=(",", ":")).encode()
                   + b"\n" for event in events)
    raw += json.dumps(malformed, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    first = import_jsonl(raw)
    second = import_jsonl(raw)
    assert first == second
    assert {item.code for item in first.diagnostics} == {
        "invalid_transition", "missing_parent", "sequence_gap"
    }
    assert CausalLedger(first.events).export_jsonl() == CausalLedger(second.events).export_jsonl()

    source = tmp_path / "malformed.jsonl"
    source.write_bytes(raw)
    replay_outputs = []
    replay_diagnostics = []
    import sys

    old_argv = sys.argv
    try:
        for _ in range(2):
            sys.argv = ["omniagent-causal-ledger", "normalize", str(source)]
            with pytest.raises(SystemExit) as exit_info:
                main()
            assert exit_info.value.code == 2
            captured = capsys.readouterr()
            replay_outputs.append(captured.out.encode())
            replay_diagnostics.append(captured.err)
    finally:
        sys.argv = old_argv
    assert replay_outputs[0] == replay_outputs[1]
    assert replay_diagnostics[0] == replay_diagnostics[1]
    diagnostic_codes = {
        item["code"] for item in json.loads(replay_diagnostics[0])["diagnostics"]
    }
    assert diagnostic_codes == {"invalid_transition", "missing_parent", "sequence_gap"}


def test_conflicting_transition_and_duplicate_ids_are_diagnosed():
    first = Event.create("run-1", "agent-a", "agent", 1, EventKind.AGENT_STARTED)
    second = Event.create("run-1", "agent-a", "agent", 2, EventKind.AGENT_FINISHED)
    ledger = CausalLedger([first, second])
    assert {item.code for item in ledger.validate()} == {"invalid_transition"}
    encoded = ledger.export_jsonl()
    result = import_jsonl(encoded + encoded.splitlines()[0] + b"\n")
    assert any(item.code == "duplicate_id" for item in result.diagnostics)


def test_cli_normalize_is_byte_stable(tmp_path, capsys):
    source = tmp_path / "events.jsonl"
    source.write_bytes(CausalLedger(reversed(history())).export_jsonl())
    normalized = []
    for _ in range(2):
        try:
            main_args = ["omniagent-causal-ledger", "normalize", str(source)]
            import sys

            old_argv = sys.argv
            sys.argv = main_args
            main()
        finally:
            sys.argv = old_argv
        normalized.append(capsys.readouterr().out.encode())
    assert normalized[0] == normalized[1]
    assert normalized[0] == CausalLedger(history()).export_jsonl()


def test_event_schema_identity_and_payload_are_immutable():
    payload = {"nested": [{"value": 1}]}
    event = Event.create("run-1", "agent-a", "agent", 1,
                         EventKind.AGENT_STARTED, payload=payload)
    payload["nested"][0]["value"] = 2
    assert event.payload["nested"][0]["value"] == 1
    with pytest.raises(TypeError):
        event.payload["nested"][0]["value"] = 3

    wrong_schema = event.to_dict()
    wrong_schema["schema_version"] = 2
    with pytest.raises(ValueError, match="unsupported event schema"):
        Event.from_dict(wrong_schema)

    wrong_identity = event.to_dict()
    wrong_identity["event_id"] = "0" * 64
    with pytest.raises(ValueError, match="deterministic event identity"):
        Event.from_dict(wrong_identity)

    circular = []
    circular.append(circular)
    with pytest.raises(ValueError, match="finite JSON data"):
        Event.create("run-1", "agent-b", "agent", 1, EventKind.AGENT_STARTED,
                     payload={"loop": circular})


def test_import_limits_and_duplicate_json_keys_are_diagnostics():
    encoded = CausalLedger(history()).export_jsonl()
    byte_limited = import_jsonl(encoded, max_input_bytes=len(encoded) - 1)
    assert [item.code for item in byte_limited.diagnostics] == ["input_limit"]

    event_limited = import_jsonl(encoded, max_events=1)
    assert [item.code for item in event_limited.diagnostics] == ["event_limit"]

    duplicate_key = b'{"schema_version":1,"schema_version":1}\n'
    duplicate_result = import_jsonl(duplicate_key)
    assert [item.code for item in duplicate_result.diagnostics] == ["invalid_event"]
    assert "duplicate JSON object key" in duplicate_result.diagnostics[0].detail

    invalid_encoding = import_jsonl(b"\xff\n")
    assert [item.code for item in invalid_encoding.diagnostics] == ["invalid_event"]
    unencodable_text = import_jsonl("\ud800")
    assert [item.code for item in unencodable_text.diagnostics] == ["invalid_encoding"]


def test_cli_bounds_file_reads_and_reports_structured_diagnostics(tmp_path, capsys):
    source = tmp_path / "oversized.jsonl"
    source.write_bytes(b"x" * 32)
    import sys

    old_argv = sys.argv
    try:
        sys.argv = ["omniagent-causal-ledger", "validate", str(source),
                    "--max-input-bytes", "8"]
        with pytest.raises(SystemExit) as exit_info:
            main()
        assert exit_info.value.code == 2
    finally:
        sys.argv = old_argv
    captured = capsys.readouterr()
    assert json.loads(captured.err) == {
        "diagnostics": [{"code": "input_limit", "detail": "input exceeds byte limit",
                         "event_id": ""}]
    }


def test_cross_run_parent_and_cycle_are_detected():
    root = Event.create("run-1", "agent-a", "agent", 1, EventKind.AGENT_STARTED)
    foreign = Event.create("run-2", "agent-b", "agent", 1,
                           EventKind.AGENT_STARTED, (root.event_id,))
    assert "cross_run_parent" in {item.code for item in CausalLedger([root, foreign]).validate()}

    left = Event.create("run-3", "agent-left", "agent", 1, EventKind.AGENT_STARTED)
    right = Event.create("run-3", "agent-right", "agent", 1, EventKind.AGENT_STARTED)
    object.__setattr__(left, "parents", (CausalReference(right.event_id),))
    object.__setattr__(right, "parents", (CausalReference(left.event_id),))
    cyclic = CausalLedger([left, right])
    assert {item.code for item in cyclic.validate()} == {"cycle"}
    with pytest.raises(ValueError, match="cycle detected"):
        cyclic.causal_order("run-3")
