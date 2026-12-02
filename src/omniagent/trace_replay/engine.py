"""Side-effect-free replay primitives and deterministic divergence diagnosis."""

from __future__ import annotations

import random
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .model import TraceEvent


@dataclass(frozen=True, slots=True)
class DivergenceReport:
    diverged: bool
    first_index: int | None
    expected: dict[str, Any] | None
    actual: dict[str, Any] | None
    before: tuple[dict[str, Any], ...]
    after: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "diverged": self.diverged,
            "first_index": self.first_index,
            "expected": self.expected,
            "actual": self.actual,
            "before": list(self.before),
            "after": list(self.after),
        }


def compare_events(
    expected: Iterable[TraceEvent], actual: Iterable[TraceEvent], *, context: int = 2
) -> DivergenceReport:
    """Compare ordered decisions; context bounds both sides of the first mismatch."""
    if context < 0:
        raise ValueError("context must be non-negative")
    left, right = list(expected), list(actual)
    limit = max(len(left), len(right))
    mismatch = next(
        (
            i
            for i in range(limit)
            if i >= len(left) or i >= len(right) or left[i].as_dict() != right[i].as_dict()
        ),
        None,
    )
    if mismatch is None:
        return DivergenceReport(False, None, None, None, (), ())
    start, stop = max(0, mismatch - context), min(limit, mismatch + context + 1)
    before = tuple(e.as_dict() for e in left[start:mismatch])
    after = tuple(e.as_dict() for e in left[mismatch + 1 : stop])
    return DivergenceReport(
        True,
        mismatch,
        left[mismatch].as_dict() if mismatch < len(left) else None,
        right[mismatch].as_dict() if mismatch < len(right) else None,
        before,
        after,
    )


class ReplayDriver:
    """Supplies recorded tool outputs and deterministic time/randomness to a replay."""

    def __init__(
        self,
        events: Iterable[TraceEvent],
        *,
        seed: int = 0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.events = tuple(events)
        self.random = random.Random(seed)
        self._clock = clock or (lambda: 0.0)
        self._tool_results: dict[str, deque[Any]] = {}
        for event in self.events:
            if event.kind == "tool_result":
                call_id = event.payload.get("call_id")
                if not isinstance(call_id, str) or not call_id:
                    raise ValueError(f"tool_result at sequence {event.sequence} lacks call_id")
                self._tool_results.setdefault(call_id, deque()).append(event.payload.get("result"))
        self.actual_decisions: list[TraceEvent] = []

    def now(self) -> float:
        return self._clock()

    def tool_result(self, call_id: str) -> Any:
        """Return the recorded value; never invoke a tool or repeat its side effect."""
        values = self._tool_results.get(call_id)
        if not values:
            raise KeyError(f"no recorded tool result for call_id {call_id!r}")
        return values.popleft()

    def decide(self, *, step_id: str, causal_id: str, decision: Any) -> TraceEvent:
        event = TraceEvent(
            run_id=self.events[0].run_id if self.events else "replay",
            step_id=step_id,
            causal_id=causal_id,
            kind="decision",
            payload={"decision": decision},
            sequence=len(self.actual_decisions),
        )
        self.actual_decisions.append(event)
        return event

    def run_decisions(
        self, execute: Callable[[ReplayDriver], Iterable[TraceEvent]]
    ) -> DivergenceReport:
        """Run orchestration logic against the driver and compare its decision stream."""
        actual = list(execute(self))
        expected = [event for event in self.events if event.kind == "decision"]
        return compare_events(expected, actual)
