from __future__ import annotations

import asyncio

import pytest

from omniagent.event_streams import ChannelClosed, EventChannel, EventEnvelope, OverflowPolicy


def event(sequence: int, *, terminal: bool = False) -> EventEnvelope:
    return EventEnvelope(
        "run-1",
        "agent-1",
        sequence,
        float(sequence),
        {"kind": "progress", "sequence": sequence},
        terminal,
    )


def test_fanout_drops_oldest_for_slow_subscriber_and_retains_terminal() -> None:
    async def run() -> None:
        channel = EventChannel(capacity=2)
        fast = channel.subscribe(capacity=3)
        slow = channel.subscribe(capacity=1, policy=OverflowPolicy.DROP_OLDEST)

        await channel.publish(event(1))
        assert await fast.get() == event(1)
        await channel.publish(event(2))
        await channel.publish(event(3, terminal=True))

        assert await fast.get() == event(2)
        assert await fast.get() == event(3, terminal=True)
        assert await slow.get() == event(3, terminal=True)
        assert slow.metrics["dropped"] == 2
        await channel.shutdown()

    asyncio.run(run())


def test_blocking_publish_is_released_by_consumer_and_shutdown() -> None:
    async def run() -> None:
        channel = EventChannel(capacity=1)
        subscriber = channel.subscribe(capacity=1, policy=OverflowPolicy.BLOCK)
        await channel.publish(event(1))
        blocked = asyncio.create_task(channel.publish(event(2)))
        await asyncio.sleep(0)
        assert not blocked.done()
        assert await subscriber.get() == event(1)
        await asyncio.wait_for(blocked, timeout=0.2)
        assert await subscriber.get() == event(2)

        await channel.publish(event(3))
        blocked = asyncio.create_task(channel.publish(event(4)))
        await asyncio.sleep(0)
        await channel.cancel()
        with pytest.raises(ChannelClosed):
            await asyncio.wait_for(blocked, timeout=0.2)

    asyncio.run(run())


def test_sequence_validation_is_monotonic_per_run() -> None:
    async def run() -> None:
        channel = EventChannel(capacity=2)
        await channel.publish(event(1))
        with pytest.raises(ValueError, match="sequence"):
            await channel.publish(event(1))

        await channel.publish(event(2, terminal=True))
        with pytest.raises(ValueError, match="terminal"):
            await channel.publish(event(3))

    asyncio.run(run())


def test_disconnect_policy_ejects_only_slow_subscriber() -> None:
    async def run() -> None:
        channel = EventChannel(capacity=2)
        slow = channel.subscribe(capacity=1, policy=OverflowPolicy.DISCONNECT)
        fast = channel.subscribe(capacity=3)
        await channel.publish(event(1))
        await channel.publish(event(2))
        await channel.publish(event(3, terminal=True))

        assert await fast.get() == event(1)
        assert await fast.get() == event(2)
        assert await fast.get() == event(3, terminal=True)
        assert slow.metrics["disconnected"]
        await channel.shutdown()

    asyncio.run(run())


def test_cancel_preserves_queued_terminal_and_bounds_retained_events() -> None:
    async def run() -> None:
        channel = EventChannel(capacity=3)
        subscriber = channel.subscribe(capacity=2, policy=OverflowPolicy.DROP_OLDEST)
        await channel.publish(event(1))
        await channel.publish(event(2))
        await channel.publish(event(3, terminal=True))

        await channel.cancel()

        assert await subscriber.get() == event(2)
        assert await subscriber.get() == event(3, terminal=True)
        with pytest.raises(ChannelClosed):
            await subscriber.get()
        assert subscriber.metrics["queued"] == 0

    asyncio.run(run())


def test_envelope_rejects_invalid_runtime_types() -> None:
    with pytest.raises(ValueError, match="run_id"):
        EventEnvelope(1, "agent", 0, 0.0, {})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="timestamp"):
        EventEnvelope("run", "agent", 0, float("nan"), {})
