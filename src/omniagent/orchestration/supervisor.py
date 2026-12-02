"""Validated plans and deterministic resumable supervision."""

from __future__ import annotations

import inspect
import json
import math
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from ..cancellation_runtime import (
    CancellationReason,
    CancellationRequested,
    CancellationToken,
)
from ..policy import Policy, evaluate
from ..trace import EventLedger


class TaskState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    agent: str
    depends_on: tuple[str, ...] = ()
    input: dict[str, Any] = field(default_factory=dict)
    max_attempts: int = 1
    cost: float = 0


@dataclass(frozen=True)
class OrchestrationPlan:
    version: int
    run_id: str
    tasks: tuple[TaskSpec, ...]
    max_concurrency: int = 1
    max_tokens: int = 100000
    max_cost: float = math.inf

    def validate(self) -> None:
        if self.version != 1 or not self.run_id or not self.tasks:
            raise ValueError("plan requires version 1, run_id, and tasks")
        if self.max_concurrency < 1 or self.max_tokens < 0 or self.max_cost < 0:
            raise ValueError("invalid execution budget")
        ids = [task.task_id for task in self.tasks]
        if len(ids) != len(set(ids)) or any(not x for x in ids):
            raise ValueError("task ids must be unique and non-empty")
        known = set(ids)
        for task in self.tasks:
            if not task.agent or task.max_attempts < 1 or task.cost < 0:
                raise ValueError(f"invalid task: {task.task_id}")
            if len(task.depends_on) != len(set(task.depends_on)):
                raise ValueError(f"duplicate dependency for {task.task_id}")
            missing = sorted(set(task.depends_on) - known)
            if missing:
                raise ValueError(f"unknown dependencies for {task.task_id}: {missing}")
        pending, visited = set(ids), set[str]()
        while pending:
            ready = sorted(task_id for task_id in pending if
                           set(next(t for t in self.tasks if t.task_id == task_id).depends_on)
                           <= visited)
            if not ready:
                raise ValueError(f"dependency cycle among: {sorted(pending)}")
            visited.update(ready)
            pending.difference_update(ready)

    def ready(self, states: dict[str, TaskState]) -> list[str]:
        return sorted(task.task_id for task in self.tasks
                      if states[task.task_id] == TaskState.PENDING
                      and all(states[dep] == TaskState.SUCCEEDED for dep in task.depends_on))


@dataclass(frozen=True)
class AgentResult:
    ok: bool
    output: dict[str, Any] = field(default_factory=dict)
    evidence: tuple[str, ...] = ()
    error: dict[str, Any] | None = None
    tokens: int = 0
    cost: float = 0


@dataclass(frozen=True)
class Handoff:
    version: int
    run_id: str
    task_id: str
    agent: str
    inputs: dict[str, Any]
    output: dict[str, Any]
    evidence: tuple[str, ...]
    failure: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_plan(path: str | Path) -> OrchestrationPlan:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) - {
        "version", "run_id", "tasks", "max_concurrency", "max_tokens", "max_cost"
    }:
        raise ValueError("invalid plan fields")
    tasks = []
    for raw in data.get("tasks", []):
        if not isinstance(raw, dict) or set(raw) - {
            "task_id", "agent", "depends_on", "input", "max_attempts", "cost"
        }:
            raise ValueError("invalid task fields")
        tasks.append(TaskSpec(str(raw["task_id"]), str(raw["agent"]),
                              tuple(raw.get("depends_on", [])), raw.get("input", {}),
                              raw.get("max_attempts", 1), raw.get("cost", 0)))
    plan = OrchestrationPlan(data.get("version", 1), str(data.get("run_id", "")),
                             tuple(tasks), data.get("max_concurrency", 1),
                             data.get("max_tokens", 100000), data.get("max_cost", math.inf))
    plan.validate()
    return plan


class Supervisor:
    def __init__(self, plan: OrchestrationPlan, agents: dict[str, Callable[..., AgentResult]],
                 store: str | Path, *, policy: Policy | None = None,
                 cancellation: CancellationToken | None = None,
                 drain_grace_seconds: float = 0.1,
                 initial_state: dict[str, Any] | None = None):
        plan.validate()
        self.plan, self.agents, self.ledger, self.policy = plan, agents, EventLedger(store), policy
        self.cancellation = cancellation or CancellationToken()
        if (not isinstance(drain_grace_seconds, (int, float))
                or isinstance(drain_grace_seconds, bool)
                or not math.isfinite(drain_grace_seconds) or drain_grace_seconds < 0):
            raise ValueError("drain_grace_seconds must be finite and non-negative")
        self.drain_grace_seconds = drain_grace_seconds
        self.initial_state = initial_state or {}
        self.tasks = {task.task_id: task for task in plan.tasks}

    def _run_agent(self, task_id: str, dependencies: dict[str, Any],
                   token: CancellationToken) -> AgentResult:
        agent = self.agents[self.tasks[task_id].agent]
        try:
            try:
                parameters = tuple(inspect.signature(agent).parameters.values())
            except (TypeError, ValueError):
                parameters = ()
            accepts_token = len(parameters) >= 3 or any(
                parameter.kind == inspect.Parameter.VAR_POSITIONAL for parameter in parameters
            )
            result = (agent(self.tasks[task_id].input, dependencies, token) if accepts_token
                      else agent(self.tasks[task_id].input, dependencies))
            token.check()
            if not isinstance(result, AgentResult):
                raise TypeError("agent must return AgentResult")
            return result
        except CancellationRequested as error:
            return AgentResult(False, error={"type": "cancelled", "reason": error.reason.value})
        except Exception as error:
            return AgentResult(False, error={"type": type(error).__name__,
                                             "message": str(error)})

    def run(self) -> dict[str, Any]:
        events = self.ledger.events(self.plan.run_id)
        if not any(event.kind == "run.started" for event in events):
            self.ledger.append(self.plan.run_id, "run.started", 0, {})
            events = self.ledger.events(self.plan.run_id)
        terminal_run = next((event.kind for event in reversed(events) if event.kind in {
            "run.completed", "run.failed", "run.cancelled", "run.budget_exhausted"
        }), None)
        state = {task_id: TaskState.PENDING for task_id in self.tasks}
        outputs: dict[str, dict[str, Any]] = {}
        attempts = {task_id: 0 for task_id in self.tasks}
        spent_tokens: int = 0
        spent_cost: float = 0.0
        recovered_outputs = self.initial_state.get("outputs", {})
        if not isinstance(recovered_outputs, dict):
            raise ValueError("recovered outputs must be an object")
        for task_id, output in recovered_outputs.items():
            if task_id not in self.tasks or not isinstance(output, dict):
                raise ValueError("recovered outputs contain an unknown task or invalid output")
            outputs[task_id] = output
            state[task_id] = TaskState.SUCCEEDED
        counters = self.initial_state.get("budget_counters", {})
        if not isinstance(counters, dict):
            raise ValueError("recovered budget counters must be an object")
        spent_tokens = counters.get("tokens", 0)
        spent_cost = counters.get("cost", 0)
        if (isinstance(spent_tokens, bool) or not isinstance(spent_tokens, int) or spent_tokens < 0
                or isinstance(spent_cost, bool) or not isinstance(spent_cost, (int, float))
                or spent_cost < 0):
            raise ValueError("recovered budget counters are invalid")
        for event in events:
            # The trace is authoritative, including work committed after a snapshot.
            payload = event.payload
            if event.sequence <= self.initial_state.get("checkpoint_event_cursor", 0):
                continue
            if event.kind == "task.completed":
                state[payload["task_id"]] = TaskState.SUCCEEDED
                outputs[payload["task_id"]] = payload["output"]
                spent_tokens += payload["tokens"]
                spent_cost += payload["cost"]
            elif event.kind == "task.failed":
                task_id = payload["task_id"]
                attempts[task_id] = payload["attempt"]
                # Budget exhaustion pauses work rather than consuming an agent attempt.
                if payload.get("error", {}).get("type") == "budget_exhausted":
                    attempts[task_id] = max(0, attempts[task_id] - 1)
                if payload.get("terminal"):
                    state[task_id] = TaskState.FAILED
            elif event.kind == "task.cancelled":
                state[payload["task_id"]] = TaskState.CANCELLED
        order: list[str] = []
        accounted = sum(1 for event in events
                        if event.kind in {"task.completed", "task.failed"})
        if accounted:
            order.extend(event.payload["task_id"] for event in events
                         if event.kind in {"task.completed", "task.failed"})
        peak, stopped = 0, False
        cancelled = self.cancellation.cancelled or terminal_run == "run.cancelled"
        if terminal_run is not None:
            stopped = terminal_run in {"run.budget_exhausted", "run.cancelled"}
        while True:
            try:
                self.cancellation.check()
            except CancellationRequested:
                cancelled = stopped = True
                break
            ready = self.plan.ready(state)
            if not ready:
                break
            candidates = []
            for task_id in ready:
                task = self.tasks[task_id]
                if attempts[task_id] >= task.max_attempts:
                    continue
                active_policy = self.policy or Policy.from_dict(
                    {"rules": [{"effect": "allow"}]}
                )
                decision = evaluate(active_policy, tool=task.agent, capabilities=set(),
                                    run_id=self.plan.run_id)
                self.ledger.append(self.plan.run_id, "policy.decision", 0,
                                   {"task_id": task_id, "decision": decision.to_dict()})
                if not decision.allowed:
                    state[task_id] = TaskState.CANCELLED
                    continue
                if spent_cost + task.cost > self.plan.max_cost:
                    stopped = True
                    break
                candidates.append(task_id)
            if stopped or not candidates:
                break
            batch = candidates[:self.plan.max_concurrency]
            peak = max(peak, len(batch))
            for task_id in batch:
                self.ledger.append(self.plan.run_id, "task.started", 0,
                                   {"task_id": task_id, "attempt": attempts[task_id] + 1})
            pool = ThreadPoolExecutor(max_workers=len(batch))
            futures = {
                pool.submit(self._run_agent, task_id,
                            {dep: outputs[dep] for dep in self.tasks[task_id].depends_on},
                            self.cancellation.child()): task_id
                for task_id in batch
            }
            results = []
            pending = set(futures)
            drain_end = None
            while pending:
                done, pending = wait(pending, timeout=0.01, return_when=FIRST_COMPLETED)
                for future in done:
                    results.append((futures[future], future.result()))
                try:
                    self.cancellation.check()
                except CancellationRequested:
                    cancelled = stopped = True
                if self.cancellation.cancelled:
                    cancelled = stopped = True
                    if drain_end is None:
                        self.ledger.append(self.plan.run_id, "cancellation.drain_started", 0,
                                           {"grace_seconds": self.drain_grace_seconds,
                                            "task_ids": sorted(futures[future]
                                                               for future in pending)})
                        drain_end = time.monotonic() + self.drain_grace_seconds
                    if time.monotonic() >= drain_end:
                        break
            if pending:
                drained_done, pending = wait(pending, timeout=max(0.0, drain_end - time.monotonic())
                                             if drain_end is not None else 0)
                for future in drained_done:
                    results.append((futures[future], future.result()))
                for future in pending:
                    future.cancel()
                pool.shutdown(wait=False, cancel_futures=True)
                for future in pending:
                    task_id = futures[future]
                    state[task_id] = TaskState.CANCELLED
                    cancellation = self.cancellation.cancellation
                    assert cancellation is not None
                    reason = cancellation.reason.value
                    self.ledger.append(self.plan.run_id, "task.cancelled", 0,
                                       {"task_id": task_id,
                                        "reason": reason})

                    def record_late_result(completed: Future[AgentResult],
                                           task_id: str = task_id,
                                           reason: str = reason) -> None:
                        if not completed.cancelled():
                            self.ledger.append(
                                self.plan.run_id,
                                "task.late_result",
                                0,
                                {"task_id": task_id,
                                 "result_ok": completed.exception() is None,
                                 "reason": reason},
                            )

                    future.add_done_callback(record_late_result)
                self.ledger.append(self.plan.run_id, "cancellation.drain_finished", 0,
                                   {"pending": sorted(futures[future] for future in pending),
                                    "completed": sorted(task_id for task_id, _ in results)})
            else:
                pool.shutdown(wait=True)
                if drain_end is not None:
                    self.ledger.append(self.plan.run_id, "cancellation.drain_finished", 0,
                                       {"pending": [],
                                        "completed": sorted(task_id for task_id, _ in results)})
            for task_id, result in sorted(results):
                if self.cancellation.cancelled:
                    cancelled = stopped = True
                    cancellation = self.cancellation.cancellation
                    assert cancellation is not None
                    self.ledger.append(self.plan.run_id, "task.cancelled", 0,
                                       {"task_id": task_id,
                                        "reason": cancellation.reason.value})
                    self.ledger.append(self.plan.run_id, "task.late_result", 0,
                                       {"task_id": task_id, "result_ok": result.ok,
                                        "reason": cancellation.reason.value})
                    state[task_id] = TaskState.CANCELLED
                    continue
                task = self.tasks[task_id]
                attempts[task_id] += 1
                if len(order) >= accounted:
                    order.append(task_id)
                if isinstance(result.error, dict) and result.error.get("type") == "cancelled":
                    state[task_id] = TaskState.CANCELLED
                    self.ledger.append(self.plan.run_id, "task.cancelled", 0,
                                       {"task_id": task_id,
                                        "reason": result.error.get("reason", "requested")})
                elif (result.ok and spent_tokens + result.tokens <= self.plan.max_tokens
                        and spent_cost + result.cost + task.cost <= self.plan.max_cost):
                    outputs[task_id] = result.output
                    spent_tokens += result.tokens
                    spent_cost += result.cost + task.cost
                    state[task_id] = TaskState.SUCCEEDED
                    handoff = Handoff(1, self.plan.run_id, task_id, task.agent,
                                      task.input, result.output, result.evidence)
                    self.ledger.append(self.plan.run_id, "task.completed", 0,
                                       {"task_id": task_id, "output": result.output,
                                        "tokens": result.tokens, "cost": result.cost + task.cost,
                                        "handoff": handoff.to_dict()})
                else:
                    budget_failure = (result.ok or spent_tokens + result.tokens
                                      > self.plan.max_tokens)
                    if budget_failure:
                        attempts[task_id] -= 1
                    terminal = attempts[task_id] >= task.max_attempts
                    if budget_failure:
                        stopped = True
                    if terminal:
                        state[task_id] = (TaskState.FAILED if not result.ok
                                          else TaskState.CANCELLED)
                    self.ledger.append(self.plan.run_id, "task.failed", 0,
                                       {"task_id": task_id, "attempt": attempts[task_id],
                                        "terminal": terminal,
                                        "error": result.error or {"type": "budget_exhausted"}})
            if stopped:
                break
        for task_id, status in list(state.items()):
            if not stopped and status == TaskState.PENDING and any(state[d] in
                    {TaskState.FAILED, TaskState.CANCELLED, TaskState.BLOCKED}
                    for d in self.tasks[task_id].depends_on):
                state[task_id] = TaskState.BLOCKED
        if cancelled and terminal_run != "run.cancelled":
            self.cancellation.cancel(CancellationReason.REQUESTED)
            cancellation = self.cancellation.cancellation
            assert cancellation is not None
            drain_events = [event for event in self.ledger.events(self.plan.run_id)
                            if event.kind.startswith("cancellation.drain_")]
            if not any(event.kind == "cancellation.drain_finished" for event in drain_events):
                self.ledger.append(self.plan.run_id, "cancellation.drain_started", 0,
                                   {"grace_seconds": self.drain_grace_seconds,
                                    "task_ids": []})
                self.ledger.append(self.plan.run_id, "cancellation.drain_finished", 0,
                                   {"pending": [], "completed": []})
                drain_events = [event for event in self.ledger.events(self.plan.run_id)
                                if event.kind.startswith("cancellation.drain_")]
            drain_records: list[dict[str, object]] = [
                {"kind": event.kind, **event.payload} for event in drain_events
            ]
            for task_id, status in list(state.items()):
                if status in {TaskState.RUNNING, TaskState.PENDING}:
                    state[task_id] = TaskState.CANCELLED
                    self.ledger.append(self.plan.run_id, "task.cancelled", 0,
                                       {"task_id": task_id,
                                        "reason": cancellation.reason.value})
            self.ledger.append(self.plan.run_id, "run.cancelled", 0,
                               {"reason": cancellation.reason.value,
                                "detail": cancellation.detail,
                                "deadline": cancellation.deadline,
                                "drain_grace_seconds": self.drain_grace_seconds,
                                "drain_events": drain_records})
        elif terminal_run is None and not stopped and all(
            status in {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLED,
                       TaskState.BLOCKED}
            for status in state.values()
        ):
            kind = "run.failed" if TaskState.FAILED in state.values() else "run.completed"
            self.ledger.append(self.plan.run_id, kind, 0, {})
        return {"run_id": self.plan.run_id,
                "states": {key: value.value for key, value in sorted(state.items())},
                "outputs": outputs, "execution_order": order, "peak_concurrency": peak,
                "tokens": spent_tokens, "cost": spent_cost, "budget_exhausted": stopped,
                "replayed_events": len(events), "events": [asdict(e) for e in
                    self.ledger.events(self.plan.run_id)]}
