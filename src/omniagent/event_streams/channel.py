"""Typed, bounded event fan-out with explicit slow-consumer behavior."""

from __future__ import annotations

import asyncio
import math
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ChannelClosed(Exception):
    """Raised when an operation targets a closed channel or subscription."""


class OverflowPolicy(StrEnum):
    BLOCK = "block"
    DROP_OLDEST = "drop_oldest"
    DISCONNECT = "disconnect"


@dataclass(frozen=True)
class EventEnvelope:
    run_id: str
    agent_id: str
    sequence: int
    timestamp: float
    payload: Mapping[str, Any]
    terminal: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id:
            raise ValueError("run_id must be a non-empty string")
        if not isinstance(self.agent_id, str) or not self.agent_id:
            raise ValueError("agent_id must be a non-empty string")
        if (
            isinstance(self.sequence, bool)
            or not isinstance(self.sequence, int)
            or self.sequence < 0
        ):
            raise ValueError("sequence must be a non-negative integer")
        if isinstance(self.timestamp, bool) or not isinstance(self.timestamp, (int, float)):
            raise ValueError("timestamp must be finite and non-negative")
        if not math.isfinite(self.timestamp) or self.timestamp < 0:
            raise ValueError("timestamp must be finite and non-negative")
        if not isinstance(self.payload, Mapping):
            raise ValueError("payload must be a mapping")
        if not isinstance(self.terminal, bool):
            raise ValueError("terminal must be a boolean")


@dataclass
class _SubscriberState:
    capacity: int
    policy: OverflowPolicy
    queue: deque[EventEnvelope] = field(default_factory=deque)
    closed: bool = False
    received: int = 0
    dropped: int = 0
    high_watermark: int = 0
    disconnected: bool = False


class EventSubscription:
    def __init__(self, channel: EventChannel, state: _SubscriberState) -> None:
        self._channel = channel
        self._state = state

    async def get(self) -> EventEnvelope:
        async with self._channel._condition:
            while (
                not self._state.queue
                and not self._state.closed
                and not self._channel._closed
                and not self._channel._cancelled
            ):
                await self._channel._condition.wait()
            if self._state.queue:
                event = self._state.queue.popleft()
                self._channel._condition.notify_all()
                return event
            raise ChannelClosed("subscription is closed")

    async def close(self) -> None:
        async with self._channel._condition:
            self._state.closed = True
            self._state.queue.clear()
            self._channel._condition.notify_all()

    @property
    def metrics(self) -> dict[str, int | bool]:
        return {
            "queued": len(self._state.queue),
            "capacity": self._state.capacity,
            "received": self._state.received,
            "dropped": self._state.dropped,
            "closed": self._state.closed or self._channel._closed or self._channel._cancelled,
            "high_watermark": self._state.high_watermark,
            "disconnected": self._state.disconnected,
        }


class EventChannel:
    """Fan out validated events to bounded subscribers."""

    def __init__(self, capacity: int = 64) -> None:
        self._validate_capacity(capacity)
        self.capacity = capacity
        self._condition = asyncio.Condition()
        self._subscribers: list[_SubscriberState] = []
        self._last_sequence: dict[str, int] = {}
        self._terminal_runs: set[str] = set()
        self._closed = False
        self._cancelled = False
        self._published = 0

    @staticmethod
    def _validate_capacity(capacity: int) -> None:
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError("capacity must be a positive integer")

    def subscribe(
        self, capacity: int | None = None, policy: OverflowPolicy = OverflowPolicy.BLOCK
    ) -> EventSubscription:
        selected_capacity = self.capacity if capacity is None else capacity
        self._validate_capacity(selected_capacity)
        if not isinstance(policy, OverflowPolicy):
            raise ValueError("policy must be an OverflowPolicy")
        state = _SubscriberState(selected_capacity, policy)
        self._subscribers.append(state)
        return EventSubscription(self, state)

    async def publish(self, event: EventEnvelope, policy: OverflowPolicy | None = None) -> None:
        if not isinstance(event, EventEnvelope):
            raise TypeError("event must be an EventEnvelope")
        if policy is not None and not isinstance(policy, OverflowPolicy):
            raise ValueError("policy must be an OverflowPolicy")
        async with self._condition:
            if self._closed or self._cancelled:
                raise ChannelClosed("channel is closed")
            previous = self._last_sequence.get(event.run_id)
            if previous is not None and event.sequence <= previous:
                raise ValueError("sequence must increase monotonically per run")
            if event.run_id in self._terminal_runs:
                raise ValueError("cannot publish after a terminal run event")
            active = [state for state in self._subscribers if not state.closed]
            while any(self._must_wait(state, event, policy) for state in active):
                await self._condition.wait()
                if self._closed or self._cancelled:
                    raise ChannelClosed("channel is closed")
                active = [state for state in self._subscribers if not state.closed]
            if self._closed or self._cancelled:
                raise ChannelClosed("channel is closed")
            for state in active:
                selected = state.policy if policy is None else policy
                if len(state.queue) >= state.capacity:
                    if selected == OverflowPolicy.DISCONNECT and not event.terminal:
                        state.closed = True
                        state.disconnected = True
                        state.queue.clear()
                        continue
                    if selected == OverflowPolicy.DROP_OLDEST and not event.terminal:
                        state.queue.popleft()
                        state.dropped += 1
                    elif event.terminal:
                        # Preserve terminal delivery by evicting a progress item.
                        removable = next((item for item in state.queue if not item.terminal), None)
                        assert removable is not None
                        state.queue.remove(removable)
                        state.dropped += 1
                if not state.closed:
                    state.queue.append(event)
                    state.received += 1
                    state.high_watermark = max(state.high_watermark, len(state.queue))
            self._last_sequence[event.run_id] = event.sequence
            if event.terminal:
                self._terminal_runs.add(event.run_id)
            self._published += 1
            self._condition.notify_all()

    @staticmethod
    def _must_wait(
        state: _SubscriberState,
        event: EventEnvelope,
        policy: OverflowPolicy | None,
    ) -> bool:
        if len(state.queue) < state.capacity:
            return False
        selected = state.policy if policy is None else policy
        if selected == OverflowPolicy.BLOCK:
            return True
        return event.terminal and all(queued.terminal for queued in state.queue)

    async def shutdown(self) -> None:
        async with self._condition:
            self._closed = True
            self._condition.notify_all()

    async def cancel(self) -> None:
        async with self._condition:
            self._cancelled = True
            for state in self._subscribers:
                state.closed = True
            self._condition.notify_all()

    @property
    def metrics(self) -> dict[str, object]:
        return {
            "published": self._published,
            "closed": self._closed,
            "cancelled": self._cancelled,
            "subscribers": [
                {
                    "queued": len(state.queue),
                    "capacity": state.capacity,
                    "received": state.received,
                    "dropped": state.dropped,
                    "high_watermark": state.high_watermark,
                    "disconnected": state.disconnected,
                }
                for state in self._subscribers
            ],
        }
