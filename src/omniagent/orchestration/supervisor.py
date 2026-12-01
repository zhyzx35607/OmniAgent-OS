"""Validated plans and deterministic resumable supervision."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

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
        pending, visited = set(ids), set()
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
                 store: str | Path, *, policy: Policy | None = None):
        plan.validate()
        self.plan, self.agents, self.ledger, self.policy = plan, agents, EventLedger(store), policy
        self.tasks = {task.task_id: task for task in plan.tasks}

    def run(self) -> dict[str, Any]:
        events = self.ledger.events(self.plan.run_id)
        state = {task_id: TaskState.PENDING for task_id in self.tasks}
        outputs: dict[str, dict[str, Any]] = {}
        attempts = {task_id: 0 for task_id in self.tasks}
        spent_tokens = spent_cost = 0
        for event in events:
            payload = event.payload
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
        order = []
        accounted = sum(1 for event in events
                        if event.kind in {"task.completed", "task.failed"})
        if accounted:
            order.extend(event.payload["task_id"] for event in events
                         if event.kind in {"task.completed", "task.failed"})
        peak, stopped = 0, False
        while True:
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
            with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                futures = {
                    pool.submit(
                        self.agents[self.tasks[task_id].agent],
                        self.tasks[task_id].input,
                        {dep: outputs[dep] for dep in self.tasks[task_id].depends_on},
                    ): task_id
                    for task_id in batch
                }
                results = []
                for future in as_completed(futures):
                    task_id = futures[future]
                    try:
                        result = future.result()
                        if not isinstance(result, AgentResult):
                            raise TypeError("agent must return AgentResult")
                    except Exception as error:
                        result = AgentResult(False, error={"type": type(error).__name__,
                                                          "message": str(error)})
                    results.append((task_id, result))
            for task_id, result in sorted(results):
                task = self.tasks[task_id]
                attempts[task_id] += 1
                if len(order) >= accounted:
                    order.append(task_id)
                if (result.ok and spent_tokens + result.tokens <= self.plan.max_tokens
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
        return {"run_id": self.plan.run_id,
                "states": {key: value.value for key, value in sorted(state.items())},
                "outputs": outputs, "execution_order": order, "peak_concurrency": peak,
                "tokens": spent_tokens, "cost": spent_cost, "budget_exhausted": stopped,
                "replayed_events": len(events), "events": [asdict(e) for e in
                    self.ledger.events(self.plan.run_id)]}
