import asyncio

from omniagent.trace_stream import (
    AgentRunEvent,
    ExportCursor,
    OverflowPolicy,
    TraceStream,
    project_event,
)
from omniagent.trace_stream.scenario import _load


def test_projection_has_stable_identifiers_and_parent():
    parent = AgentRunEvent("run", 2, 20, "agent.start", "worker")
    child = AgentRunEvent(
        "run", 3, 30, "tool.call", "worker", parent_id="2", causal_id="cause"
    )
    assert project_event(parent) == project_event(parent)
    projected = project_event(child)
    assert projected.parent_span_id == project_event(parent).span_id
    assert projected.causal_id == "cause"


def test_partial_ack_retries_unacknowledged_suffix_with_resumable_cursor():
    async def run():
        calls = []

        async def export(batch, key):
            calls.append((tuple(item.sequence for item in batch), key))
            return 1 if len(calls) == 1 else len(batch)

        cursor = ExportCursor()
        stream = TraceStream(export, capacity=4, batch_size=3, cursor=cursor)
        for sequence in range(3):
            await stream.emit(AgentRunEvent("r", sequence, sequence, "step", "a"))
        await stream.close()
        assert cursor.offset == 3
        assert calls == [((0, 1, 2), "0:3"), ((1, 2), "1:3")]
    asyncio.run(run())


def test_overflow_policies_bound_queue_and_seeded_replay_is_stable():
    async def run():
        async def stalled(_batch, _key):
            await asyncio.sleep(0.01)
            return len(_batch)

        stream = TraceStream(stalled, capacity=1, batch_size=1, policy=OverflowPolicy.DROP_NEWEST)
        for sequence in range(100):
            await stream.emit(AgentRunEvent("r", sequence, sequence, "step", "a"))
        await stream.close()
        assert stream.metrics["high_watermark"] <= 1
        assert stream.metrics["dropped"] > 0
        replay = await _load(11, 200, 8, 16)
        assert replay["ordering_identical"]
        assert replay["cursor_progression_identical"]
        assert replay["metrics_identical"]
    asyncio.run(run())


def test_exporter_failure_isolated_until_sink_recovers():
    async def run():
        attempts = 0
        delivered = []

        async def flaky(batch, _key):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("sink unavailable")
            delivered.extend(batch)
            return len(batch)

        stream = TraceStream(flaky, capacity=2, batch_size=2)
        await stream.emit(AgentRunEvent("r", 0, 0, "step", "a"))
        await stream.emit(AgentRunEvent("r", 1, 1, "step", "a"))
        await stream.close()
        assert [record.sequence for record in delivered] == [0, 1]
        assert stream.cursor.offset == 2
        assert stream.metrics["failure"] == "OSError"

    asyncio.run(run())
