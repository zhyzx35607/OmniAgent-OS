from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from omniagent.cancellation import RetryPolicy, retry_async
from omniagent.cancellation_runtime import (
    CancellationReason,
    CancellationRequested,
    CancellationToken,
    await_or_cancel,
    bounded_drain,
)
from omniagent.cancellation_runtime.replay import replay_events
from omniagent.cancellation_runtime.scenario import run_scenario
from omniagent.deadline_runtime import DeadlineContext
from omniagent.orchestration import AgentResult, OrchestrationPlan, Supervisor, TaskSpec
from omniagent.run_state import Event as RunEvent
from omniagent.run_state import Projection
from omniagent.tool_journal import JournalDispatcher, JsonlJournal


def test_nested_propagation_is_typed_and_idempotent() -> None:
    parent = CancellationToken()
    child = parent.child()
    grandchild = child.child()

    assert parent.cancel(CancellationReason.SHUTDOWN, "operator request")
    assert not parent.cancel(CancellationReason.FAILURE)
    child_cancellation = child.cancellation
    grandchild_cancellation = grandchild.cancellation
    assert child_cancellation is not None
    assert grandchild_cancellation is not None
    assert child_cancellation.reason is CancellationReason.SHUTDOWN
    assert grandchild_cancellation.reason is CancellationReason.SHUTDOWN
    try:
        grandchild.check()
    except CancellationRequested as error:
        assert error.reason is CancellationReason.SHUTDOWN
    else:
        raise AssertionError("cancelled checkpoint did not raise")


def test_deadline_is_inherited_and_becomes_typed_cancellation() -> None:
    now = [4.0]
    deadline = DeadlineContext.after(2.0, clock=lambda: now[0])
    parent = CancellationToken(deadline=deadline)
    child = parent.child()
    assert child.deadline is deadline
    now[0] = 6.0
    try:
        child.check()
    except CancellationRequested as error:
        assert error.reason is CancellationReason.DEADLINE
    else:
        raise AssertionError("expired cancellation deadline did not raise")


def test_explicit_child_deadline_is_capped_and_cancel_metadata_propagates() -> None:
    now = [10.0]
    parent_deadline = DeadlineContext.after(5.0, clock=lambda: now[0])
    child_deadline = DeadlineContext.after(20.0, clock=lambda: now[0])
    parent = CancellationToken(deadline=parent_deadline, clock=lambda: now[0])
    child = parent.child(deadline=child_deadline)

    assert child.deadline is not None
    assert child.deadline.expires_at == parent_deadline.expires_at
    parent.cancel(CancellationReason.SHUTDOWN, "stop")
    assert child.cancellation == parent.cancellation


def test_deadline_interrupts_active_awaitable_and_child_rebases_clocks() -> None:
    async def run() -> None:
        parent_now = [100.0]
        child_now = [5.0]
        parent_deadline = DeadlineContext.after(4.0, clock=lambda: parent_now[0])
        requested_deadline = DeadlineContext.after(2.0, clock=lambda: child_now[0])
        parent = CancellationToken(deadline=parent_deadline)
        child = parent.child(deadline=requested_deadline)
        assert child.deadline is not None
        assert child.deadline.clock is parent_deadline.clock
        assert child.deadline.expires_at == 102.0

        entered = asyncio.Event()

        async def active() -> None:
            entered.set()
            await asyncio.Event().wait()

        operation = asyncio.create_task(await_or_cancel(active(), child))
        await entered.wait()
        child_now[0] = 7.0
        parent_now[0] = 102.0
        try:
            await asyncio.wait_for(operation, timeout=0.2)
        except CancellationRequested as error:
            assert error.reason is CancellationReason.DEADLINE
        else:
            raise AssertionError("deadline did not interrupt active awaitable")

    asyncio.run(run())


def test_bounded_drain_reports_late_result_and_is_repeatable() -> None:
    first = run_scenario()
    assert first == run_scenario()
    assert first["reason"] == "requested"
    assert first["idempotent"]
    assert first["drain_pending"] == ["queued"]
    assert {event["kind"] for event in first["events"]} >= {
        "task.cancelled", "cancellation.drain_started", "cancellation.drain_finished",
        "task.late_result",
    }


def test_bounded_drain_validates_grace_and_cancels_remaining_tasks() -> None:
    async def run() -> None:
        token = CancellationToken()
        task = asyncio.create_task(asyncio.Event().wait())
        result = await bounded_drain({"active": task}, token, 0)
        assert result.pending == ("active",)
        assert task.cancelled()

    asyncio.run(run())


def test_bounded_drain_returns_when_task_suppresses_cancellation() -> None:
    async def run() -> None:
        token = CancellationToken()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def resistant() -> None:
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()

        task = asyncio.create_task(resistant())
        await entered.wait()
        result = await asyncio.wait_for(
            bounded_drain({"resistant": task}, token, 0.01), timeout=0.2
        )
        assert result.pending == ("resistant",)
        assert not task.done()
        release.set()
        await task

    asyncio.run(run())


def test_supervisor_propagates_cancellation_and_records_terminal_outcome(tmp_path) -> None:
    entered = threading.Event()
    token = CancellationToken()

    def agent(inputs, dependencies, cancellation):
        entered.set()
        while True:
            cancellation.check()

    plan = OrchestrationPlan(1, "cancel-run", (TaskSpec("agent-task", "agent"),))
    supervisor = Supervisor(plan, {"agent": agent}, tmp_path / "cancel.sqlite",
                            cancellation=token, drain_grace_seconds=0.01)
    result_holder: dict[str, Any] = {}
    runner = threading.Thread(target=lambda: result_holder.setdefault("result", supervisor.run()))
    runner.start()
    assert entered.wait(timeout=1)
    token.cancel(CancellationReason.SHUTDOWN, "test shutdown")
    runner.join(timeout=1)

    assert not runner.is_alive()
    assert result_holder["result"]["states"]["agent-task"] == "cancelled"
    events = supervisor.ledger.events("cancel-run")
    assert any(event.kind == "run.cancelled" and
               event.payload["reason"] == "shutdown" for event in events)
    assert any(event.kind == "cancellation.drain_finished" for event in events)
    projection = Projection()
    for event in events:
        if event.kind in {
            "run.started", "run.cancelled", "task.started", "task.cancelled",
            "task.late_result", "cancellation.drain_started", "cancellation.drain_finished",
        }:
            assert projection.apply(RunEvent("cancel-run", event.kind, event.timestamp,
                                             str(event.sequence), event.payload))
    assert projection.state is not None
    assert projection.state.status == "cancelled"
    assert projection.state.tasks["agent-task"].status == "cancelled"


def test_supervisor_discards_sync_result_returned_after_cancellation(tmp_path) -> None:
    entered = threading.Event()
    release = threading.Event()
    token = CancellationToken()

    def agent(inputs, dependencies, cancellation):
        entered.set()
        release.wait()
        return AgentResult(True, output={"late": True})

    plan = OrchestrationPlan(1, "late-run", (TaskSpec("agent-task", "agent"),))
    supervisor = Supervisor(plan, {"agent": agent}, tmp_path / "late.sqlite",
                            cancellation=token, drain_grace_seconds=0.01)
    result_holder: dict[str, Any] = {}
    runner = threading.Thread(target=lambda: result_holder.setdefault("result", supervisor.run()))
    runner.start()
    assert entered.wait(timeout=5)
    token.cancel(CancellationReason.SHUTDOWN, "test shutdown")
    try:
        runner.join(timeout=5)
        assert not runner.is_alive(), "supervisor did not finish its bounded cancellation drain"
    finally:
        release.set()
        runner.join(timeout=5)

    assert not runner.is_alive(), "supervisor thread remained alive after releasing the agent"
    assert result_holder["result"]["states"]["agent-task"] == "cancelled"
    event_deadline = time.monotonic() + 5
    events = supervisor.ledger.events("late-run")
    while not any(event.kind == "task.late_result" for event in events):
        if time.monotonic() >= event_deadline:
            break
        time.sleep(0.01)
        events = supervisor.ledger.events("late-run")
    assert any(event.kind == "task.late_result" for event in events)
    assert not any(event.kind == "task.completed" for event in events)


def test_tool_dispatch_stops_active_awaitable_and_journals_reason(tmp_path) -> None:
    async def run() -> None:
        token = CancellationToken()
        dispatcher = JournalDispatcher(JsonlJournal(tmp_path / "tool.jsonl"))
        entered = asyncio.Event()

        async def handler(payload, *, cancellation_token):
            entered.set()
            await cancellation_token.wait()

        invocation = asyncio.create_task(
            dispatcher.invoke("tool", {}, handler, idempotency_key="cancel-key",
                              cancellation=token)
        )
        await entered.wait()
        token.cancel(CancellationReason.SHUTDOWN, "shutdown")
        try:
            await invocation
        except CancellationRequested as error:
            assert error.reason is CancellationReason.SHUTDOWN
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("cancelled tool call returned")
        state = next(iter(dispatcher.journal.states().values()))
        assert state.state.value == "cancelled"
        assert state.error == "shutdown"

    asyncio.run(run())


def test_versioned_replay_reports_nested_propagation_races_and_deadline() -> None:
    events = [
        {"type": "header", "version": 1},
        {"type": "task.start", "id": "outer"},
        {"type": "task.start", "id": "inner", "parent": "outer"},
        {"type": "cancel", "id": "outer", "reason": "deadline_exceeded"},
        {"type": "complete", "id": "inner"},
        {"type": "complete", "id": "outer"},
    ]
    first = replay_events(events)
    assert first == replay_events(events)
    assert first["states"] == {"run": "running", "outer": "cancelled", "inner": "cancelled"}
    assert first["completion_races"] == [
        {"id": "inner", "winner": "cancelled", "late_event": "complete"},
        {"id": "outer", "winner": "cancelled", "late_event": "complete"},
    ]
    assert first["orphaned_work"] == ["inner", "outer"]
    assert first["propagation_order"] == replay_events(events)["propagation_order"]


def test_retry_policy_stops_on_cancellation_and_retries_transient_failure() -> None:
    async def run() -> None:
        attempts = 0

        async def operation(_attempt: int) -> str:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("temporary")
            return "ok"

        result = await retry_async(operation, policy=RetryPolicy(2, 0, 0))
        assert result == "ok" and attempts == 2

        token = CancellationToken()
        token.cancel(CancellationReason.SHUTDOWN)
        try:
            await retry_async(operation, cancellation=token)
        except CancellationRequested as error:
            assert error.reason is CancellationReason.SHUTDOWN
        else:
            raise AssertionError("retry proceeded after cancellation")

    asyncio.run(run())
