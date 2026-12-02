"""Deterministic, bounded asynchronous execution for validated task graphs."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .model import CancellationPolicy, FailurePolicy, TaskGraph, TaskSpec, TaskState

Runner = Callable[[TaskSpec], Any | Awaitable[Any]]
EventSink = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class TaskOutcome:
    task_id: str
    state: TaskState
    attempts: int = 0
    result: Any = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"task_id": self.task_id, "state": self.state.value,
                "attempts": self.attempts, "result": self.result, "error": self.error}


class TaskDeadlineExceeded(Exception):
    """A task's own deadline elapsed before its runner completed."""


class ExecutionEngine:
    """Run eligible graph nodes in lexical order, within a fixed concurrency bound."""

    def __init__(self, graph: TaskGraph, runner: Runner, *, max_concurrency: int = 4,
                 failure_policy: FailurePolicy = FailurePolicy.CONTINUE,
                 cancellation_policy: CancellationPolicy = CancellationPolicy.CANCEL_ALL,
                 capabilities: frozenset[str] = frozenset(), event_sink: EventSink | None = None,
                 clock: Callable[[], float] = time.monotonic):
        graph.validate()
        if type(max_concurrency) is not int or max_concurrency < 1:
            raise ValueError("max_concurrency must be a positive integer")
        self.graph = graph
        self.runner = runner
        self.max_concurrency = max_concurrency
        self.failure_policy = FailurePolicy(failure_policy)
        self.cancellation_policy = CancellationPolicy(cancellation_policy)
        self.capabilities = frozenset(capabilities)
        self.event_sink = event_sink
        self.clock = clock
        self.outcomes = {task.task_id: TaskOutcome(task.task_id, TaskState.PENDING)
                         for task in graph.tasks}
        self.events: list[dict[str, Any]] = []
        self._attempts = {task.task_id: 0 for task in graph.tasks}
        self._tasks = {task.task_id: task for task in graph.tasks}
        self._cancelled = False

    def cancel(self) -> None:
        """Request cancellation; queued work is cancelled and running work is interrupted."""
        self._cancelled = True
        if self.cancellation_policy in {CancellationPolicy.CANCEL_RUNNING,
                                        CancellationPolicy.CANCEL_ALL}:
            for task in getattr(self, "_active", {}):
                task.cancel()

    async def run(self, *, deadline_seconds: float | None = None,
                  cancel_event: asyncio.Event | None = None) -> dict[str, Any]:
        if deadline_seconds is not None and deadline_seconds <= 0:
            raise ValueError("deadline_seconds must be positive")
        deadline = self.clock() + deadline_seconds if deadline_seconds is not None else None
        ordered = self.graph.topological_order()
        active: dict[asyncio.Task[Any], str] = {}
        self._active = active
        while any(out.state in {TaskState.PENDING, TaskState.READY, TaskState.RUNNING}
                  for out in self.outcomes.values()):
            if cancel_event is not None and cancel_event.is_set():
                self._cancelled = True
            if self._cancelled:
                if self.cancellation_policy in {CancellationPolicy.CANCEL_PENDING,
                                                CancellationPolicy.CANCEL_ALL}:
                    for task_id in ordered:
                        if self.outcomes[task_id].state in {TaskState.PENDING, TaskState.READY}:
                            self._transition(task_id, TaskState.CANCELLED, "execution_cancelled")
                if self.cancellation_policy in {CancellationPolicy.CANCEL_RUNNING,
                                                CancellationPolicy.CANCEL_ALL}:
                    for running in active:
                        running.cancel()
            if deadline is not None and self.clock() >= deadline:
                for task_id in ordered:
                    if self.outcomes[task_id].state in {TaskState.PENDING, TaskState.READY}:
                        self._transition(task_id, TaskState.TIMED_OUT, "execution_deadline")
                for running in active:
                    running.cancel()

            self._propagate()
            capacity = self.max_concurrency - len(active)
            may_schedule = (not self._cancelled or
                            self.cancellation_policy == CancellationPolicy.CANCEL_RUNNING)
            if may_schedule and (deadline is None or self.clock() < deadline):
                ready = [task_id for task_id in ordered
                         if self.outcomes[task_id].state in {TaskState.PENDING, TaskState.READY}
                         and all(self.outcomes[d].state == TaskState.SUCCEEDED
                                 for d in self._tasks[task_id].depends_on)]
                for task_id in ready[:capacity]:
                    spec = self._tasks[task_id]
                    missing = spec.required_capabilities - self.capabilities
                    if missing:
                        self._attempts[task_id] += 1
                        self._transition(task_id, TaskState.FAILED, "missing_capability",
                                         error=("missing capabilities: "
                                                + ", ".join(sorted(missing))))
                        continue
                    self._attempts[task_id] += 1
                    self._transition(task_id, TaskState.RUNNING, "dependencies_succeeded",
                                     attempt=self._attempts[task_id])
                    active[asyncio.create_task(self._execute(spec, deadline))] = task_id

            if not active:
                if all(out.state not in {TaskState.PENDING, TaskState.READY, TaskState.RUNNING}
                       for out in self.outcomes.values()):
                    break
                # A dependency transition may have unlocked work on the next loop.
                self._propagate()
                if not any(out.state in {TaskState.PENDING, TaskState.READY}
                           for out in self.outcomes.values()):
                    break
                continue

            timeout = None if deadline is None else max(0.0, deadline - self.clock())
            done, _ = await asyncio.wait(active, timeout=timeout,
                                         return_when=asyncio.FIRST_COMPLETED)
            if not done and deadline is not None:
                continue
            for task in sorted(done, key=lambda item: active[item]):
                task_id = active.pop(task)
                try:
                    result = task.result()
                except asyncio.CancelledError:
                    state = (TaskState.CANCELLED if self._cancelled else TaskState.TIMED_OUT)
                    self._transition(task_id, state,
                                     "execution_cancelled" if state == TaskState.CANCELLED
                                     else "task_deadline")
                except TaskDeadlineExceeded as exc:
                    self._transition(task_id, TaskState.TIMED_OUT, "task_deadline",
                                     error=str(exc))
                except Exception as exc:  # task failures are data in the execution report
                    if self._attempts[task_id] < self._tasks[task_id].max_attempts:
                        self._transition(task_id, TaskState.READY, "retry",
                                         error=f"{type(exc).__name__}: {exc}")
                    else:
                        self._transition(task_id, TaskState.FAILED, "attempts_exhausted",
                                         error=f"{type(exc).__name__}: {exc}")
                else:
                    self._transition(task_id, TaskState.SUCCEEDED, "completed", result=result)

        states = [self.outcomes[task_id].state for task_id in ordered]
        status = ("failed" if any(s in {TaskState.FAILED, TaskState.TIMED_OUT} for s in states)
                  else "cancelled" if TaskState.CANCELLED in states else "succeeded")
        return {"schema_version": 1, "graph_id": self.graph.graph_id,
                "outcomes": [self.outcomes[task_id].to_dict() for task_id in ordered],
                "events": list(self.events), "status": status,
                "summary": {state.value: states.count(state) for state in TaskState}}

    async def _execute(self, spec: TaskSpec, deadline: float | None) -> Any:
        remaining = None if deadline is None else deadline - self.clock()
        if remaining is not None and remaining <= 0:
            raise asyncio.CancelledError
        value = self.runner(spec)
        if inspect.isawaitable(value):
            if spec.deadline_seconds is not None:
                task_timeout = spec.deadline_seconds
                if remaining is not None:
                    task_timeout = min(task_timeout, remaining)
                try:
                    return await asyncio.wait_for(value, task_timeout)
                except TimeoutError as exc:
                    if deadline is not None and self.clock() >= deadline:
                        raise asyncio.CancelledError from exc
                    raise TaskDeadlineExceeded("task deadline exceeded") from exc
            if remaining is not None:
                try:
                    return await asyncio.wait_for(value, remaining)
                except TimeoutError as exc:
                    raise asyncio.CancelledError from exc
            return await value
        return value

    def _propagate(self) -> None:
        changed = True
        while changed:
            changed = False
            for task_id in self.graph.topological_order():
                if self.outcomes[task_id].state not in {TaskState.PENDING, TaskState.READY}:
                    continue
                prerequisites = [self.outcomes[item].state
                                 for item in self._tasks[task_id].depends_on]
                if any(state in {TaskState.FAILED, TaskState.SKIPPED, TaskState.CANCELLED,
                                 TaskState.TIMED_OUT} for state in prerequisites):
                    self._transition(task_id, TaskState.SKIPPED, "dependency_failed")
                    changed = True
                elif (self.failure_policy == FailurePolicy.FAIL_FAST and
                      any(out.state in {TaskState.FAILED, TaskState.TIMED_OUT}
                          for out in self.outcomes.values())):
                    self._transition(task_id, TaskState.SKIPPED, "fail_fast")
                    changed = True

    def _transition(
        self,
        task_id: str,
        state: TaskState,
        decision: str,
        *,
        result: Any = None,
        error: str | None = None,
        attempt: int | None = None,
    ) -> None:
        self.outcomes[task_id] = TaskOutcome(task_id, state, self._attempts[task_id], result, error)
        self._emit({"type": "transition", "task_id": task_id, "state": state.value,
                    "decision": decision, "attempt": attempt or self._attempts[task_id],
                    **({"error": error} if error is not None else {})})

    def _emit(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        if self.event_sink is not None:
            self.event_sink(dict(event))
