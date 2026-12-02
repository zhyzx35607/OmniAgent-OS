"""Typed tool budgets and bounded execution with auditable termination."""

from __future__ import annotations

import multiprocessing
import signal
import threading
import time

try:
    import resource
except ImportError:  # pragma: no cover
    resource = None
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
        return {
            "cpu_time_ms": self.cpu_time_ms,
            "memory_bytes": self.memory_bytes,
            "output_bytes": self.output_bytes,
            "wall_time_ms": self.wall_time_ms,
        }

    def inherited(self, override: BudgetLimits | None) -> BudgetLimits:
        if override is None:
            return self
        return BudgetLimits(
            **{key: min(value, getattr(override, key)) for key, value in self.to_dict().items()}
        )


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
        return {
            "run_id": self.run_id,
            "tool_id": self.tool_id,
            "event": self.event,
            "termination_reason": self.termination_reason,
            "usage": self.usage,
        }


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
    cpu_time_ms: int | None = None,
    memory_bytes: int | None = None,
) -> BudgetResult:
    """Run a callable with a hard wall deadline and capped output collector.

    Callable executes in an isolated process with POSIX CPU/address-space rlimits.
    """
    started = time.monotonic_ns()
    output = bytearray()
    lock = threading.Lock()
    limit = budget.limits
    if cpu_time_ms is not None and (type(cpu_time_ms) is not int or cpu_time_ms < 0):
        raise ValueError("cpu_time_ms must be a nonnegative integer")
    if memory_bytes is not None and (type(memory_bytes) is not int or memory_bytes < 0):
        raise ValueError("memory_bytes must be a nonnegative integer")

    measured = {"cpu_time_ms": cpu_time_ms or 0, "memory_bytes": memory_bytes or 0}

    def usage() -> dict[str, int]:
        return {
            "cpu_time_ms": measured["cpu_time_ms"],
            "memory_bytes": measured["memory_bytes"],
            "output_bytes": len(output),
            "wall_time_ms": (time.monotonic_ns() - started) // 1_000_000,
        }

    def fail(reason: TerminationReason) -> None:
        event = BudgetEvent(
            budget.run_id, budget.tool_id, "budget.exhausted", reason.value, usage()
        )
        raise BudgetExhausted(reason, event)

    def check(*, check_wall: bool = True) -> None:
        current = usage()
        if current["cpu_time_ms"] > limit.cpu_time_ms:
            fail(TerminationReason.CPU_LIMIT)
        if current["memory_bytes"] > limit.memory_bytes:
            fail(TerminationReason.MEMORY_LIMIT)
        if check_wall and limit.wall_time_ms and current["wall_time_ms"] >= limit.wall_time_ms:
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

    def worker(conn, cpu_limit, mem_limit):
        try:
            if resource is not None:
                if cpu_limit:
                    secs = max(1, (cpu_limit + 999) // 1000)
                    resource.setrlimit(resource.RLIMIT_CPU, (secs, secs))
                if mem_limit:
                    resource.setrlimit(resource.RLIMIT_AS, (mem_limit, mem_limit))
            result = operation(lambda chunk: conn.send(("output", chunk)))
            conn.send(("result", result))
        except BaseException as error:
            try:
                conn.send(("error", type(error).__name__, str(error)))
            except (BrokenPipeError, OSError):
                pass
        finally:
            conn.close()

    check()
    method = "fork" if "fork" in multiprocessing.get_all_start_methods() else "spawn"
    ctx = multiprocessing.get_context(method)
    receiver, sender = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=worker, args=(sender, limit.cpu_time_ms, limit.memory_bytes))
    try:
        proc.start()
        sender.close()
        value = None
        while proc.is_alive() or receiver.poll():
            proc.join(0.005)
            if receiver.poll():
                try:
                    message = receiver.recv()
                except EOFError:
                    break
                if message[0] == "output":
                    write(message[1])
                elif message[0] == "result":
                    value = message[1]
                else:
                    if message[1] == "MemoryError":
                        fail(TerminationReason.MEMORY_LIMIT)
                    error = RuntimeError(f"tool {message[1]}: {message[2]}")
                    error.budget_event = BudgetEvent(
                        budget.run_id,
                        budget.tool_id,
                        "tool.failed",
                        TerminationReason.TOOL_ERROR.value,
                        usage(),
                    )
                    raise error
            elapsed_ms = (time.monotonic_ns() - started) // 1_000_000
            if limit.wall_time_ms and elapsed_ms >= limit.wall_time_ms:
                proc.terminate()
                proc.join()
                fail(TerminationReason.WALL_LIMIT)
            check()
        if proc.exitcode and proc.exitcode < 0:
            reason = (
                TerminationReason.CPU_LIMIT
                if proc.exitcode in (-signal.SIGXCPU, -signal.SIGKILL)
                else TerminationReason.MEMORY_LIMIT
            )
            fail(reason)
        check()
    except BudgetExhausted:
        if proc.is_alive():
            proc.kill()
            proc.join()
        raise
    except Exception as error:
        event = BudgetEvent(
            budget.run_id,
            budget.tool_id,
            "tool.failed",
            TerminationReason.TOOL_ERROR.value,
            usage(),
        )
        error.budget_event = event
        raise
    finally:
        receiver.close()
    event = BudgetEvent(budget.run_id, budget.tool_id, "tool.completed", None, usage())
    return BudgetResult(value, bytes(output), event)
