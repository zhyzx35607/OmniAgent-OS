"""Bounded asynchronous projection and resumable trace export."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


def _stable_id(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class AgentRunEvent:
    run_id: str
    sequence: int
    timestamp_ns: int
    kind: str
    agent_id: str
    parent_id: str | None = None
    causal_id: str | None = None
    attributes: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.run_id or not self.agent_id or not self.kind:
            raise ValueError("run_id, agent_id, and kind are required")
        if isinstance(self.sequence, bool) or self.sequence < 0:
            raise ValueError("sequence must be non-negative")
        if isinstance(self.timestamp_ns, bool) or self.timestamp_ns < 0:
            raise ValueError("timestamp_ns must be non-negative")
        json.dumps(dict(self.attributes), allow_nan=False)


@dataclass(frozen=True)
class TraceSpanRecord:
    run_id: str
    span_id: str
    parent_span_id: str | None
    causal_id: str
    event_id: str
    sequence: int
    timestamp_ns: int
    name: str
    attributes: dict[str, Any]


def project_event(event: AgentRunEvent) -> TraceSpanRecord:
    event_key = str(event.sequence)
    span_id = _stable_id(event.run_id, "span", event.agent_id, event_key, event.kind)
    parent = (
        _stable_id(event.run_id, "span", event.agent_id, event.parent_id, "agent.start")
        if event.parent_id
        else None
    )
    causal = event.causal_id or _stable_id(event.run_id, "causal", event_key)
    return TraceSpanRecord(
        event.run_id,
        span_id,
        parent,
        causal,
        _stable_id(event.run_id, "event", event_key),
        event.sequence,
        event.timestamp_ns,
        event.kind,
        dict(event.attributes),
    )


class OverflowPolicy(StrEnum):
    BLOCK = "block"
    DROP_NEWEST = "drop_newest"
    DROP_OLDEST = "drop_oldest"


class ExportCursor:
    """Monotonic acknowledgement cursor used as the stable idempotency key."""

    def __init__(self, offset: int = 0):
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("cursor offset must be non-negative")
        self.offset = offset

    def advance(self, offset: int) -> None:
        if offset < self.offset:
            raise ValueError("cursor cannot move backwards")
        self.offset = offset


Exporter = Callable[[list[TraceSpanRecord], str], Awaitable[int]]


class TraceStream:
    """Serial exporter worker with bounded producer queue and isolated failures."""

    def __init__(
        self,
        exporter: Exporter,
        *,
        capacity: int = 1024,
        batch_size: int = 64,
        policy: OverflowPolicy = OverflowPolicy.BLOCK,
        cursor: ExportCursor | None = None,
    ) -> None:
        if capacity < 1 or batch_size < 1:
            raise ValueError("capacity and batch_size must be positive")
        if not isinstance(policy, OverflowPolicy):
            raise ValueError("policy must be an OverflowPolicy")
        self.exporter = exporter
        self.capacity = capacity
        self.batch_size = batch_size
        self.policy = policy
        self.cursor = cursor or ExportCursor()
        self._queue: deque[TraceSpanRecord] = deque()
        self._condition = asyncio.Condition()
        self._worker: asyncio.Task[None] | None = None
        self._closed = False
        self._failure: BaseException | None = None
        self._accepted = 0
        self._dropped = 0
        self._exported = 0
        self._processed = 0
        self._high_watermark = 0
        self._in_flight = 0
        self._active_batch_size = 0
        self._last_sequence: dict[str, int] = {}
        self._started = time.perf_counter()

    async def start(self) -> None:
        if self._closed:
            raise RuntimeError("trace stream is closed")
        if self._worker is None:
            self._worker = asyncio.create_task(self._run())

    async def emit(self, event: AgentRunEvent) -> bool:
        record = project_event(event)
        await self.start()
        async with self._condition:
            if self._closed:
                raise RuntimeError("trace stream is closed")
            previous = self._last_sequence.get(event.run_id)
            if previous is not None and event.sequence <= previous:
                raise ValueError("event sequence must increase monotonically per run")
            self._last_sequence[event.run_id] = event.sequence
            if self.policy == OverflowPolicy.BLOCK:
                await self._condition.wait_for(
                    lambda: len(self._queue) < self.capacity or self._closed
                )
                if self._closed:
                    raise RuntimeError("trace stream is closed")
            elif len(self._queue) >= self.capacity:
                self._dropped += 1
                if self.policy == OverflowPolicy.DROP_NEWEST:
                    return False
                if self._queue:
                    self._queue.popleft()
                else:
                    self._dropped += 1
                    return False
            self._queue.append(record)
            self._processed += 1
            self._accepted += 1
            self._high_watermark = max(self._high_watermark, len(self._queue))
            self._condition.notify_all()
            return True

    async def _run(self) -> None:
        while True:
            async with self._condition:
                await self._condition.wait_for(lambda: self._queue or self._closed)
                if not self._queue and self._closed:
                    return
                batch = [
                    self._queue.popleft()
                    for _ in range(min(self.batch_size, len(self._queue)))
                ]
                self._in_flight = len(batch)
                self._active_batch_size = len(batch)
                self._condition.notify_all()
            offset = self.cursor.offset
            while True:
                try:
                    acknowledged = await self.exporter(batch, f"{offset}:{offset + len(batch)}")
                    if isinstance(acknowledged, bool) or not isinstance(acknowledged, int):
                        raise ValueError("exporter acknowledgement must be an integer count")
                    if not 0 <= acknowledged <= len(batch):
                        raise ValueError("exporter acknowledgement outside batch")
                    if acknowledged == 0:
                        raise RuntimeError("exporter made no progress")
                    self.cursor.advance(offset + acknowledged)
                    self._exported += acknowledged
                    remaining_in_batch = len(batch) - acknowledged
                    async with self._condition:
                        self._in_flight -= acknowledged
                        self._condition.notify_all()
                    if acknowledged == len(batch):
                        self._active_batch_size = 0
                        break
                    batch = batch[acknowledged:]
                    self._active_batch_size = remaining_in_batch
                    offset = self.cursor.offset
                except asyncio.CancelledError:
                    raise
                except BaseException as error:
                    self._failure = error
                    # Keep execution independent from a failed sink and retain ordering.
                    await asyncio.sleep(0.01)

    async def close(self) -> None:
        if self._closed:
            if self._worker:
                await self._worker
            return
        async with self._condition:
            self._closed = True
            self._condition.notify_all()
        if self._worker:
            await self._worker

    @property
    def metrics(self) -> dict[str, int | float | str | None]:
        elapsed = max(time.perf_counter() - self._started, 1e-9)
        return {
            "accepted": self._accepted,
            "dropped": self._dropped,
            "exported": self._exported,
            "cursor": self.cursor.offset,
            "queued": len(self._queue),
            "capacity": self.capacity,
            "high_watermark": self._high_watermark,
            "throughput_per_second": self._exported / elapsed,
            "failure": type(self._failure).__name__ if self._failure else None,
        }
