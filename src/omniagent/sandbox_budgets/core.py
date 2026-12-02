"""Typed tool budgets and bounded execution with auditable termination."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


class TerminationReason(StrEnum):
    CPU_LIMIT = "cpu_limit_exceeded"
    MEMORY_LIMIT = "memory_limit_exceeded"
    OUTPUT_LIMIT = "output_limit_exceeded"
    WALL_LIMIT = "wall_clock_limit_exceeded"
    TOOL_ERROR = "tool_error"


@dataclass(frozen=True)
class BudgetLimits:
    cpu_time_ms: int
    memory_bytes: int
    output_bytes: int
    wall_time_ms: int

    def __post_init__(self) -> None:
        for name, value in self.to_dict().items():
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")

    def to_dict(self) -> dict[str, int]:
        return {"cpu_time_ms": self.cpu_time_ms, "memory_bytes": self.memory_bytes,
                "output_bytes": self.output_bytes, "wall_time_ms": self.wall_time_ms}

    def inherited(self, override: BudgetLimits | None) -> BudgetLimits:
        if override is None:
            return self
        return BudgetLimits(**{
            key: min(value, getattr(override, key)) for key, value in self.to_dict().items()
        })


@dataclass(frozen=True)
class BudgetPolicy:
    run_id: str
    limits: BudgetLimits

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ValueError("run_id must be non-empty")

    def for_tool(self, tool_id: str, limits: BudgetLimits | None = None) -> ToolBudget:
        if not tool_id:
            raise ValueError("tool_id must be non-empty")
        return ToolBudget(self.run_id, tool_id, self.limits.inherited(limits))


@dataclass(frozen=True)
class ToolBudget:
    run_id: str
    tool_id: str
    limits: BudgetLimits


@dataclass(frozen=True)
class BudgetEvent:
    run_id: str
    tool_id: str
    event: str
    termination_reason: str | None
    usage: dict[str, int]

    def to_dict(self) -> dict[str, object]:
        return {"run_id": self.run_id, "tool_id": self.tool_id, "event": self.event,
                "termination_reason": self.termination_reason, "usage": self.usage}


class BudgetExhausted(RuntimeError):
    def __init__(self, reason: TerminationReason, event: BudgetEvent):
        self.reason = reason
        self.event = event
        super().__init__(reason.value)


@dataclass(frozen=True)
class BudgetResult:
    value: object
    output: bytes
    event: BudgetEvent


def execute_tool[T](
    budget: ToolBudget,
    operation: Callable[[Callable[[bytes], None]], T],
    *,
    cpu_time_ms: int = 0,
    memory_bytes: int = 0,
) -> BudgetResult:
    """Run a callable with a hard wall deadline and capped output collector.

    Tool code emits bytes through ``write``. CPU and memory measurements are
    supplied by the sandbox worker, since portable Python cannot measure a
    thread's memory footprint or preempt arbitrary CPU-bound Python code.
    """
    if type(cpu_time_ms) is not int or cpu_time_ms < 0:
        raise ValueError("cpu_time_ms must be a nonnegative integer")
    if type(memory_bytes) is not int or memory_bytes < 0:
        raise ValueError("memory_bytes must be a nonnegative integer")
    started = time.monotonic_ns()
    output = bytearray()
    lock = threading.Lock()
    limit = budget.limits

    def usage() -> dict[str, int]:
        return {"cpu_time_ms": cpu_time_ms, "memory_bytes": memory_bytes,
                "output_bytes": len(output),
                "wall_time_ms": (time.monotonic_ns() - started) // 1_000_000}

    def fail(reason: TerminationReason) -> None:
        event = BudgetEvent(budget.run_id, budget.tool_id, "budget.exhausted", reason.value,
                            usage())
        raise BudgetExhausted(reason, event)

    def check(*, check_wall: bool = True) -> None:
        current = usage()
        if current["cpu_time_ms"] > limit.cpu_time_ms:
            fail(TerminationReason.CPU_LIMIT)
        if current["memory_bytes"] > limit.memory_bytes:
            fail(TerminationReason.MEMORY_LIMIT)
        if check_wall and current["wall_time_ms"] >= limit.wall_time_ms:
            fail(TerminationReason.WALL_LIMIT)

    def write(chunk: bytes) -> None:
        if not isinstance(chunk, bytes):
            raise TypeError("output must be bytes")
        with lock:
            room = max(0, limit.output_bytes - len(output))
            output.extend(chunk[:room])
            if len(chunk) > room:
                fail(TerminationReason.OUTPUT_LIMIT)
        check()

    check()
    try:
        value = operation(write)
        check()
    except BudgetExhausted:
        raise
    except Exception as error:
        event = BudgetEvent(budget.run_id, budget.tool_id, "tool.failed",
                            TerminationReason.TOOL_ERROR.value, usage())
        error.budget_event = event
        raise
    event = BudgetEvent(budget.run_id, budget.tool_id, "tool.completed", None, usage())
    return BudgetResult(value, bytes(output), event)
