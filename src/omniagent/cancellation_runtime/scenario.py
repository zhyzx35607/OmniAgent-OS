"""Deterministic nested-agent cancellation demonstration."""

from __future__ import annotations

import asyncio
from typing import Any

from .core import CancellationReason, CancellationRequested, CancellationToken, bounded_drain


async def _run() -> dict[str, Any]:
    events: list[dict[str, object]] = []
    run = CancellationToken()
    agent = run.child()
    tool = agent.child()

    async def active_tool() -> str:
        await tool.checkpoint()
        return "unreachable"

    active = asyncio.create_task(active_tool())
    run.cancel(CancellationReason.REQUESTED, "scenario shutdown")
    repeated_cancel = run.cancel(CancellationReason.FAILURE, "ignored duplicate")
    try:
        await active
    except CancellationRequested as error:
        events.append({"kind": "task.cancelled", "reason": error.reason.value})

    async def slow_cleanup() -> str:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return "late-result"
        return "completed"

    queued = asyncio.create_task(slow_cleanup())
    drain = await bounded_drain({"queued": queued}, CancellationToken(), 0.01,
                                emit=events.append)
    if queued.result() == "late-result":
        events.append({"kind": "task.late_result", "task_id": "queued"})
    tool_cancellation = tool.cancellation
    assert tool_cancellation is not None
    return {
        "reason": tool_cancellation.reason.value,
        "idempotent": not repeated_cancel,
        "drain_pending": list(drain.pending),
        "events": events,
    }


def run_scenario() -> dict[str, Any]:
    return asyncio.run(_run())
