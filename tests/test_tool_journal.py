import asyncio
import json

import pytest

from omniagent.deadline_runtime import DeadlineContext, DeadlineExceeded
from omniagent.tool_journal import JournalDispatcher, JsonlJournal
from omniagent.tool_journal.model import InvocationState, JournalEvent, payload_digest


def test_torn_tail_is_truncated_and_dispatching_becomes_uncertain(tmp_path):
    path = tmp_path / "journal.jsonl"
    journal = JsonlJournal(path)
    payload = {"amount": 8}
    journal.append(
        JournalEvent(
            "inv-1",
            "key-1",
            "charge",
            payload_digest(payload),
            InvocationState.INTENDED,
            "t0",
            payload=payload,
        )
    )
    journal.append(
        JournalEvent(
            "inv-1",
            "key-1",
            "charge",
            payload_digest(payload),
            InvocationState.DISPATCHING,
            "t1",
            payload=payload,
        )
    )
    with path.open("ab") as stream:
        stream.write(b'{"version":')
    recovered = JsonlJournal(path)
    assert recovered.states()["inv-1"].state == InvocationState.DISPATCHING
    recovered.recover("t2")
    assert recovered.states()["inv-1"].state == InvocationState.UNCERTAIN
    assert recovered.recovery_plan()[0]["action"] == "manual_resolution"


def test_dispatch_deduplicates_success_and_refuses_uncertain_redispatch(tmp_path):
    journal = JsonlJournal(tmp_path / "journal.jsonl")
    dispatcher = JournalDispatcher(journal)
    calls = 0

    async def handler(payload):
        nonlocal calls
        calls += 1
        return {"ok": payload["value"]}

    assert asyncio.run(
        dispatcher.invoke("lookup", {"value": 3}, handler, idempotency_key="key-1")
    ) == {"ok": 3}
    assert asyncio.run(
        dispatcher.invoke("lookup", {"value": 3}, handler, idempotency_key="key-1")
    ) == {"ok": 3}
    assert calls == 1

    payload = {"value": 4}
    journal.append(
        JournalEvent(
            "inv-uncertain",
            "key-2",
            "lookup",
            payload_digest(payload),
            InvocationState.INTENDED,
            "t0",
            payload=payload,
        )
    )
    journal.append(
        JournalEvent(
            "inv-uncertain",
            "key-2",
            "lookup",
            payload_digest(payload),
            InvocationState.DISPATCHING,
            "t1",
            payload=payload,
        )
    )
    journal.recover("t2")
    with pytest.raises(RuntimeError, match="outcome is uncertain"):
        asyncio.run(dispatcher.invoke("lookup", payload, handler, idempotency_key="key-2"))
    assert calls == 1

    async def idempotent_handler(value, *, idempotency_key):
        nonlocal calls
        calls += 1
        return {"key": idempotency_key, "value": value["value"]}

    assert asyncio.run(
        dispatcher.invoke(
            "lookup",
            payload,
            idempotent_handler,
            idempotency_key="key-2",
            at_most_once_supported=True,
        )
    ) == {"key": "key-2", "value": 4}
    assert calls == 2


def test_replay_summary_is_deterministic_and_redacted(tmp_path, capsys):
    path = tmp_path / "journal.jsonl"
    journal = JsonlJournal(path)
    payload = {"secret": "private-value"}
    digest = payload_digest(payload)
    journal.append(
        JournalEvent(
            "inv-1", "key-1", "tool", digest, InvocationState.INTENDED, "t0", payload=payload
        )
    )
    journal.append(
        JournalEvent(
            "inv-1", "key-1", "tool", digest, InvocationState.DISPATCHING, "t1", payload=payload
        )
    )
    journal.recover("t2")
    first = json.dumps(JsonlJournal(path).recovery_plan(), sort_keys=True)
    second = json.dumps(JsonlJournal(path).recovery_plan(), sort_keys=True)
    assert first == second
    assert "private-value" not in first
    assert JsonlJournal(path).recovery_plan()[0]["action"] == "manual_resolution"


def test_deadline_rejects_before_dispatch_and_propagates_remaining_time(tmp_path):
    journal = JsonlJournal(tmp_path / "deadline.jsonl")
    dispatcher = JournalDispatcher(journal)
    now = [10.0]
    context = DeadlineContext.after(3.0, clock=lambda: now[0])
    seen = []

    def handler(payload, *, deadline_remaining_seconds):
        seen.append(deadline_remaining_seconds)
        return payload

    assert (
        asyncio.run(
            dispatcher.invoke(
                "tool",
                {},
                handler,
                idempotency_key="ok",
                deadline=context,
                transport_overhead_seconds=1.0,
            )
        )
        == {}
    )
    assert seen == [2.0]
    now[0] = 13.0
    with pytest.raises(DeadlineExceeded):
        asyncio.run(
            dispatcher.invoke("tool", {}, handler, idempotency_key="expired", deadline=context)
        )
    assert seen == [2.0]
    assert "expired" not in [state.idempotency_key for state in journal.states().values()]


def test_late_tool_response_is_rejected_and_left_uncertain(tmp_path):
    journal = JsonlJournal(tmp_path / "late.jsonl")
    dispatcher = JournalDispatcher(journal)
    now = [0.0]
    context = DeadlineContext.after(1.0, clock=lambda: now[0])

    async def handler(payload):
        now[0] = 1.0
        return {"stale": True}

    with pytest.raises(DeadlineExceeded):
        asyncio.run(
            dispatcher.invoke("tool", {}, handler, idempotency_key="late", deadline=context)
        )
    state = next(iter(journal.states().values()))
    assert state.state == InvocationState.UNCERTAIN
