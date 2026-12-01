"""Monotonic deadline context shared by nested runtime calls."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

Clock = Callable[[], float]


class DeadlineExceeded(TimeoutError):
    """Raised when work is attempted after its deadline."""

    classification = "deadline_exceeded"


class ExpiryClass(StrEnum):
    """Distinct terminal causes that must not be conflated by runtime adapters."""

    DEADLINE = "deadline_exceeded"
    BUDGET = "budget_exhausted"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class DeadlineContext:
    """A process-local absolute deadline measured by a monotonic clock.

    Absolute monotonic timestamps must not cross process boundaries. Use
    ``remaining_seconds`` to create bounded transport metadata instead.
    """

    expires_at: float
    clock: Clock = field(default=time.monotonic, repr=False, compare=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.expires_at, (int, float))
            or isinstance(self.expires_at, bool)
            or not math.isfinite(self.expires_at)
        ):
            raise ValueError("expires_at must be a finite number")

    @classmethod
    def after(cls, timeout_seconds: float, *, clock: Clock = time.monotonic) -> DeadlineContext:
        timeout = _duration(timeout_seconds, "timeout_seconds")
        return cls(clock() + timeout, clock)

    def remaining_seconds(self) -> float:
        """Return non-negative time left, using the injected monotonic clock."""
        return max(0.0, self.expires_at - self.clock())

    @property
    def expired(self) -> bool:
        return self.remaining_seconds() <= 0.0

    def ensure_live(self) -> float:
        remaining = self.remaining_seconds()
        if remaining <= 0.0:
            raise DeadlineExceeded("deadline exceeded")
        return remaining

    def child(
        self,
        timeout_seconds: float | None = None,
        *,
        transport_overhead_seconds: float = 0.0,
    ) -> DeadlineContext:
        """Derive a child bounded by this deadline and reserved overhead.

        The child receives at most parent remaining time less the explicit
        transport allowance, and may be further capped by ``timeout_seconds``.
        """
        overhead = _duration(transport_overhead_seconds, "transport_overhead_seconds")
        now = self.clock()
        available = max(0.0, self.expires_at - now - overhead)
        if timeout_seconds is not None:
            available = min(available, _duration(timeout_seconds, "timeout_seconds"))
        return DeadlineContext(now + available, self.clock)

    def remaining_metadata(self, *, transport_overhead_seconds: float = 0.0) -> dict[str, float]:
        """Return remaining-time metadata safe to rebase on a remote clock."""
        overhead = _duration(transport_overhead_seconds, "transport_overhead_seconds")
        return {"remaining_timeout_seconds": max(0.0, self.remaining_seconds() - overhead)}

    def child_metadata(
        self, *, transport_overhead_seconds: float = 0.0
    ) -> dict[str, float]:
        """Create bounded metadata for a child call, reserving transport time."""
        return self.remaining_metadata(transport_overhead_seconds=transport_overhead_seconds)

    @classmethod
    def from_metadata(
        cls, metadata: dict[str, float], *, clock: Clock = time.monotonic
    ) -> DeadlineContext:
        """Rebase bounded wire duration onto the receiver's own monotonic clock."""
        if set(metadata) != {"remaining_timeout_seconds"}:
            raise ValueError("invalid deadline metadata")
        return cls.after(metadata["remaining_timeout_seconds"], clock=clock)


def _duration(value: float, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return float(value)
