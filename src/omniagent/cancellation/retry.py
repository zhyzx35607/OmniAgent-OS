"""Cancellation-aware retry and bounded exponential backoff."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ..cancellation_runtime import CancellationRequested, CancellationToken


@dataclass(frozen=True)
class RetryDecision:
    retry: bool
    delay_seconds: float
    reason: str


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    initial_delay_seconds: float = 0.05
    maximum_delay_seconds: float = 1.0
    multiplier: float = 2.0

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or self.max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        for name, value in (("initial_delay_seconds", self.initial_delay_seconds),
                            ("maximum_delay_seconds", self.maximum_delay_seconds),
                            ("multiplier", self.multiplier)):
            if (not isinstance(value, int | float) or isinstance(value, bool)
                    or not math.isfinite(value) or value < 0):
                raise ValueError(f"{name} must be finite and non-negative")
        if self.multiplier < 1:
            raise ValueError("multiplier must be at least one")

    def decide(self, attempt: int, error: BaseException,
               cancellation: CancellationToken | None = None) -> RetryDecision:
        if attempt < 1:
            raise ValueError("attempt must be positive")
        if isinstance(error, CancellationRequested | asyncio.CancelledError):
            return RetryDecision(False, 0.0, "cancelled")
        if cancellation is not None:
            try:
                cancellation.check()
            except CancellationRequested:
                return RetryDecision(False, 0.0, "cancelled")
        if attempt >= self.max_attempts:
            return RetryDecision(False, 0.0, "attempt_limit")
        delay = min(self.maximum_delay_seconds,
                    self.initial_delay_seconds * self.multiplier ** (attempt - 1))
        if cancellation is not None and cancellation.deadline is not None:
            delay = min(delay, cancellation.deadline.remaining_seconds())
            if delay <= 0:
                return RetryDecision(False, 0.0, "deadline")
        return RetryDecision(True, delay, "transient_failure")


_DEFAULT_RETRY_POLICY = RetryPolicy()


async def retry_async[T](operation: Callable[[int], Awaitable[T]], *,
                      policy: RetryPolicy = _DEFAULT_RETRY_POLICY,
                      cancellation: CancellationToken | None = None,
                      retryable: Callable[[BaseException], bool] | None = None) -> T:
    """Retry transient failures; cancellation is terminal and interrupts backoff."""
    for attempt in range(1, policy.max_attempts + 1):
        if cancellation is not None:
            cancellation.check()
        try:
            return await operation(attempt)
        except (CancellationRequested, asyncio.CancelledError):
            raise
        except Exception as error:
            if retryable is not None and not retryable(error):
                raise
            decision = policy.decide(attempt, error, cancellation)
            if not decision.retry:
                raise
            if cancellation is None:
                await asyncio.sleep(decision.delay_seconds)
            else:
                from ..cancellation_runtime import await_or_cancel

                await await_or_cancel(asyncio.sleep(decision.delay_seconds), cancellation)
    raise AssertionError("retry loop exhausted without a terminal result")
