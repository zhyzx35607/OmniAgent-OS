"""Cooperative cancellation tokens and bounded asynchronous draining."""

from __future__ import annotations

import asyncio
import math
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum

from ..deadline_runtime import DeadlineContext


class CancellationReason(StrEnum):
    REQUESTED = "requested"
    DEADLINE = "deadline_exceeded"
    PARENT = "parent_cancelled"
    SHUTDOWN = "shutdown"
    BUDGET = "budget_exhausted"
    FAILURE = "failure"


class CancellationRequested(Exception):
    """Raised at a cooperative checkpoint after a token is cancelled."""

    def __init__(self, reason: CancellationReason, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason.value}: {detail}" if detail else reason.value)


@dataclass(frozen=True)
class Cancellation:
    reason: CancellationReason
    detail: str
    triggered_at: float
    deadline: float | None


@dataclass
class CancellationToken:
    """Thread-safe cancellation node whose children inherit cause and deadline."""

    deadline: DeadlineContext | None = None
    clock: Callable[[], float] = field(default=time.monotonic, repr=False, compare=False)
    parent: CancellationToken | None = field(default=None, repr=False, compare=False)
    _children: list[CancellationToken] = field(default_factory=list, init=False, repr=False)
    _cancellation: Cancellation | None = field(default=None, init=False, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.parent is not None:
            if self.deadline is None:
                self.deadline = self.parent.deadline
            with self.parent._lock:
                self.parent._children.append(self)
                inherited = self.parent._cancellation
            if inherited is not None:
                self.cancel(inherited.reason, inherited.detail,
                            triggered_at=inherited.triggered_at, deadline=inherited.deadline)

    @property
    def cancellation(self) -> Cancellation | None:
        with self._lock:
            return self._cancellation

    @property
    def cancelled(self) -> bool:
        return self.cancellation is not None

    def child(self, *, deadline: DeadlineContext | None = None) -> CancellationToken:
        if deadline is not None and self.deadline is not None:
            # Absolute monotonic timestamps are only comparable when they use
            # the same clock. Rebase the shorter remaining duration onto the
            # inherited clock before constructing the child context.
            inherited_remaining = self.deadline.remaining_seconds()
            requested_remaining = deadline.remaining_seconds()
            deadline = DeadlineContext(
                self.deadline.clock()
                + min(inherited_remaining, requested_remaining),
                self.deadline.clock,
            )
        return CancellationToken(deadline or self.deadline, self.clock, self)

    def cancel(
        self,
        reason: CancellationReason = CancellationReason.REQUESTED,
        detail: str = "",
        *,
        triggered_at: float | None = None,
        deadline: float | None = None,
    ) -> bool:
        if not isinstance(reason, CancellationReason):
            raise TypeError("reason must be a CancellationReason")
        with self._lock:
            if self._cancellation is not None:
                return False
            cancellation = Cancellation(
                reason, detail, self.clock() if triggered_at is None else triggered_at,
                (self.deadline.expires_at if self.deadline else None)
                if deadline is None else deadline,
            )
            self._cancellation = cancellation
            children = tuple(self._children)
        for child in children:
            child.cancel(reason, detail or "propagated from parent",
                         triggered_at=cancellation.triggered_at, deadline=cancellation.deadline)
        return True

    def check(self) -> None:
        cancellation = self.cancellation
        if cancellation is not None:
            raise CancellationRequested(cancellation.reason, cancellation.detail)
        if self.deadline is not None and self.deadline.expired:
            self.cancel(CancellationReason.DEADLINE)
            cancellation = self.cancellation
            assert cancellation is not None
            raise CancellationRequested(cancellation.reason, cancellation.detail)

    async def checkpoint(self) -> None:
        self.check()
        await asyncio.sleep(0)
        self.check()

    async def wait(self) -> Cancellation:
        while not self.cancelled:
            # A deadline is itself a cancellation source. Check it while
            # waiting so active operations raced by await_or_cancel are
            # interrupted even when they never reach another checkpoint.
            if self.deadline is not None and self.deadline.expired:
                self.cancel(CancellationReason.DEADLINE)
                continue
            await asyncio.sleep(0.01)
        cancellation = self.cancellation
        assert cancellation is not None
        return cancellation


@dataclass(frozen=True)
class DrainResult:
    completed: tuple[str, ...]
    pending: tuple[str, ...]
    grace_seconds: float


async def bounded_drain(
    tasks: dict[str, asyncio.Task[object]],
    token: CancellationToken,
    grace_seconds: float,
    *,
    emit: Callable[[dict[str, object]], None] | None = None,
) -> DrainResult:
    """Signal cancellation, allow cooperative cleanup, then cancel remaining tasks."""
    if not isinstance(grace_seconds, (int, float)) or isinstance(grace_seconds, bool):
        raise ValueError("grace_seconds must be finite and non-negative")
    if not math.isfinite(grace_seconds) or grace_seconds < 0:
        raise ValueError("grace_seconds must be finite and non-negative")
    token.cancel()
    if emit:
        emit({"kind": "cancellation.drain_started", "grace_seconds": float(grace_seconds),
              "tasks": sorted(tasks)})
    pending_set = {task for task in tasks.values() if not task.done()}
    if pending_set and grace_seconds:
        _, pending_set = await asyncio.wait(pending_set, timeout=float(grace_seconds))
    completed = tuple(sorted(name for name, task in tasks.items() if task.done()))
    pending = tuple(sorted(name for name, task in tasks.items() if not task.done()))
    for task in tasks.values():
        if not task.done():
            task.cancel()
    if pending:
        # Give asyncio one scheduling turn to deliver cancellation without
        # waiting on task cleanup.
        await asyncio.sleep(0)
    if pending:
        # Cancellation is cooperative too: a task may suppress CancelledError.
        # Never turn a bounded drain into an unbounded wait for such a task.
        remaining_tasks = {tasks[name] for name in pending if not tasks[name].done()}
        if remaining_tasks and grace_seconds:
            done, remaining_tasks = await asyncio.wait(
                remaining_tasks, timeout=float(grace_seconds)
            )
            if done:
                await asyncio.gather(*done, return_exceptions=True)
        for task in remaining_tasks:
            task.add_done_callback(_consume_task_result)
    if emit:
        emit({"kind": "cancellation.drain_finished", "completed": list(completed),
              "pending": list(pending)})
    return DrainResult(completed, pending, float(grace_seconds))


def _consume_task_result(task: asyncio.Task[object]) -> None:
    """Retrieve detached task exceptions after a bounded drain returns."""
    if not task.cancelled():
        task.exception()


async def await_or_cancel(awaitable: Awaitable[object], token: CancellationToken) -> object:
    """Race an operation against cancellation and cancel it at the checkpoint boundary."""
    token.check()
    operation = asyncio.ensure_future(awaitable)
    cancellation = asyncio.create_task(token.wait())
    try:
        done, _ = await asyncio.wait(
            {operation, cancellation}, return_when=asyncio.FIRST_COMPLETED
        )
        if cancellation in done:
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
            token.check()
        return await operation
    finally:
        for task in (operation, cancellation):
            if not task.done():
                task.cancel()
        await asyncio.gather(operation, cancellation, return_exceptions=True)
