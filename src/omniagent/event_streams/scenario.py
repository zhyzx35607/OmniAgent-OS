"""Deterministic demonstration of bounded event fan-out."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from .channel import ChannelClosed, EventChannel, EventEnvelope, OverflowPolicy


async def _run() -> dict[str, Any]:
    channel = EventChannel(capacity=2)
    fast = channel.subscribe(capacity=3, policy=OverflowPolicy.BLOCK)
    lossy = channel.subscribe(policy=OverflowPolicy.DROP_OLDEST)
    slow = channel.subscribe(capacity=1, policy=OverflowPolicy.DISCONNECT)

    for sequence, kind in enumerate(("tool.started", "tool.progress", "run.completed")):
        await channel.publish(
            EventEnvelope(
                "run-demo",
                "agent-1",
                sequence,
                float(sequence),
                {"kind": kind},
                terminal=kind == "run.completed",
            )
        )

    fast_events = [await fast.get() for _ in range(3)]
    lossy_events = [await lossy.get() for _ in range(2)]
    try:
        await slow.get()
    except ChannelClosed:
        disconnected = True
    else:
        disconnected = False
    metrics = channel.metrics
    await channel.shutdown()
    cancellation_channel = EventChannel(capacity=1)
    cancellation_subscriber = cancellation_channel.subscribe(capacity=1)
    await cancellation_channel.publish(
        EventEnvelope("run-cancel", "agent-1", 0, 0.0, {"kind": "cancelled"}, True)
    )
    blocked_publish = asyncio.create_task(
        cancellation_channel.publish(
            EventEnvelope("run-blocked", "agent-1", 0, 1.0, {"kind": "blocked"})
        )
    )
    await asyncio.sleep(0)
    await cancellation_channel.cancel()
    producer_released = isinstance(
        (await asyncio.gather(blocked_publish, return_exceptions=True))[0], ChannelClosed
    )
    terminal_retained = (await cancellation_subscriber.get()).payload["kind"] == "cancelled"
    try:
        await cancellation_subscriber.get()
    except ChannelClosed:
        subscriber_released = True
    else:
        subscriber_released = False
    return {
        "fast_kinds": [event.payload["kind"] for event in fast_events],
        "drop_oldest_kinds": [event.payload["kind"] for event in lossy_events],
        "drop_oldest_metrics": lossy.metrics,
        "slow_disconnected": disconnected,
        "slow_metrics": slow.metrics,
        "channel_metrics": metrics,
        "terminal_delivered": fast_events[-1].terminal and lossy_events[-1].terminal,
        "bounded_occupancy": all(
            item["high_watermark"] <= item["capacity"] for item in metrics["subscribers"]
        ),
        "cancellation_released_producer": producer_released,
        "cancellation_released_subscriber": subscriber_released,
        "cancellation_retained_terminal": terminal_retained,
    }


def main() -> None:
    print(json.dumps(asyncio.run(_run()), sort_keys=True))


if __name__ == "__main__":
    main()
