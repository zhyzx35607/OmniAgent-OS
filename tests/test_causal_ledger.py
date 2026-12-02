import json

from omniagent.causal_ledger import CausalLedger, Event, EventKind, import_jsonl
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
    ledger = CausalLedger(reversed(events))
    assert ledger.merge(events) == len(events)
    assert [event.event_id for event in ledger.causal_order("run-1")] == [
        event.event_id for event in events
    ]
    assert list(ledger.timeline("run-1")) == ["agent-a", "orchestrator", "tool-a"]
    assert ledger.export_jsonl() == CausalLedger(events).export_jsonl()
    assert not ledger.validate()


def test_import_reports_repeatable_malformed_history_diagnostics():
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
    assert {item.code for item in first.diagnostics} == {"missing_parent"}
    assert CausalLedger(first.events).export_jsonl() == CausalLedger(first.events).export_jsonl()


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
