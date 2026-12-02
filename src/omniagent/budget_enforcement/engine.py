"""Run-level admission, accounting, and cooperative preemption."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeVar

from ..runtime_budget import (
    BudgetEvent,
    BudgetExceeded,
    BudgetLimits,
    BudgetPolicy,
    BudgetTree,
    Reservation,
)

T = TypeVar("T")


class ExhaustionReason(StrEnum):
    LIMIT_EXCEEDED = "limit_exceeded"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Decision:
    admitted: bool
    reservation: Reservation | None = None
    reason: ExhaustionReason | None = None
    owner: str | None = None
    resource: str | None = None
    requested: int | None = None
    remaining: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "admitted": self.admitted,
            "reservation": self.reservation.reservation_id if self.reservation else None,
            "reason": self.reason.value if self.reason else None,
            "owner": self.owner,
            "resource": self.resource,
            "requested": self.requested,
            "remaining": self.remaining,
        }


class BudgetEngine:
    """Enforce one run policy over its shared hierarchical accounting tree.

    The engine lock makes advancing the logical clock and admitting a reservation
    one ordered operation. BudgetTree supplies atomic ancestor accounting.
    """

    def __init__(
        self,
        run_id: str,
        limits: BudgetLimits | BudgetPolicy,
        *,
        deadline_ms: int | None = None,
    ) -> None:
        policy: BudgetPolicy | None = None
        if isinstance(limits, BudgetPolicy):
            if deadline_ms is not None:
                raise ValueError("deadline must be specified by policy or deadline_ms")
            policy = limits
            limits = limits.limits
        if deadline_ms is not None and (type(deadline_ms) is not int or deadline_ms < 0):
            raise ValueError("deadline_ms must be a nonnegative integer")
        self.policy = policy or BudgetPolicy(
            limits, deadline_ms * 1_000_000 if deadline_ms is not None else None
        )
        self.run = BudgetTree(run_id, limits)
        self.deadline_ns = self.policy.deadline_ns
        self.deadline_ms = (deadline_ms if deadline_ms is not None else
                            self.deadline_ns // 1_000_000
                            if self.deadline_ns is not None else None)
        self.now_ms = 0
        self.committed_results: dict[str, object] = {}
        self._lock = threading.RLock()

    def _advance(self, now_ms: int) -> bool:
        if type(now_ms) is not int or now_ms < self.now_ms:
            raise ValueError("now_ms must be a nondecreasing nonnegative integer")
        if self.run.cancellation.cancelled:
            return False
        elapsed = now_ms - self.now_ms
        if elapsed:
            # Charge elapsed run time through the same hierarchical ledger used
            # for admission. Charging a delta avoids double-counting checkpoints.
            try:
                self.run.reserve("wall_time_ms", elapsed)
            except BudgetExceeded:
                self.now_ms = now_ms
                self.run.cancellation.cancel("budget_exhausted:wall_time_ms")
                self.run.events.append(BudgetEvent("budget.preempted", self.run.owner,
                                                   resource="wall_time_ms",
                                                   reason="limit_exceeded"))
                return False
        self.now_ms = now_ms
        if self.deadline_ns is not None and now_ms * 1_000_000 >= self.deadline_ns:
            newly_cancelled = not self.run.cancellation.cancelled
            self.run.cancellation.cancel("deadline_exceeded")
            if newly_cancelled:
                self.run.events.append(
                    BudgetEvent("budget.preempted", self.run.owner, reason="deadline_exceeded")
                )
            return False
        return not self.run.cancellation.cancelled

    def admit(
        self,
        owner: BudgetTree,
        reservation_id: str,
        amounts: dict[str, int],
        *,
        now_ms: int = 0,
    ) -> Decision:
        if not isinstance(owner, BudgetTree) or owner._root is not self.run:
            raise ValueError("owner must belong to this run")
        with self._lock:
            if not self._advance(now_ms):
                reason = (
                    ExhaustionReason.DEADLINE_EXCEEDED
                    if self.deadline_ns is not None
                    and self.now_ms * 1_000_000 >= self.deadline_ns
                    else ExhaustionReason.CANCELLED
                )
                return Decision(False, reason=reason)
            try:
                reservation = owner.reserve_many(reservation_id, amounts)
            except BudgetExceeded as error:
                return Decision(
                    False,
                    reason=ExhaustionReason.LIMIT_EXCEEDED,
                    owner=error.owner,
                    resource=error.resource,
                    requested=error.requested,
                    remaining=error.remaining,
                )
            except RuntimeError:
                return Decision(False, reason=ExhaustionReason.CANCELLED)
            return Decision(True, reservation=reservation)

    def checkpoint(self, *, now_ms: int | None = None) -> bool:
        with self._lock:
            if now_ms is not None:
                return self._advance(now_ms)
            if (self.deadline_ns is not None
                    and self.now_ms * 1_000_000 >= self.deadline_ns):
                return self._advance(self.now_ms)
            return not self.run.cancellation.cancelled

    def cancel(self, reason: str = "requested") -> bool:
        if not reason:
            raise ValueError("cancellation reason must be non-empty")
        with self._lock:
            was_cancelled = self.run.cancellation.cancelled
            self.run.cancellation.cancel(reason)
            if not was_cancelled:
                self.run.events.append(BudgetEvent("budget.preempted", self.run.owner,
                                                   reason=reason))
            return not was_cancelled

    def checkpoint_or_raise(self, *, now_ms: int | None = None) -> None:
        """Cooperative checkpoint suitable for agent and tool execution hooks."""
        if not self.checkpoint(now_ms=now_ms):
            raise RuntimeError(f"run preempted: {self.run.cancellation.reason}")

    def execute(self, operation: Callable[[], T], *, now_ms: int | None = None) -> T:
        """Run one synchronous agent/tool unit between cooperative checkpoints."""
        self.checkpoint_or_raise(now_ms=now_ms)
        result = operation()
        self.checkpoint_or_raise()
        return result

    async def execute_async(
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        now_ms: int | None = None,
    ) -> T:
        """Run an awaitable with cancellation racing and checkpoints at boundaries."""
        self.checkpoint_or_raise(now_ms=now_ms)
        task = asyncio.ensure_future(operation())
        watcher = asyncio.create_task(self._wait_cancelled())
        try:
            done, _ = await asyncio.wait(
                {task, watcher}, return_when=asyncio.FIRST_COMPLETED
            )
            if watcher in done and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise RuntimeError(f"run preempted: {self.run.cancellation.reason}")
            result = await task
            self.checkpoint_or_raise()
            return result
        finally:
            if not watcher.done():
                watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    async def _wait_cancelled(self) -> None:
        while self.checkpoint():
            await asyncio.sleep(0.01)

    def commit_result(self, result_id: str, value: object) -> None:
        if not result_id:
            raise ValueError("result_id must be non-empty")
        with self._lock:
            self.committed_results.setdefault(result_id, value)
