"""Replayable, event-producing scheduler for finite task DAGs."""

from __future__ import annotations

import heapq
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omniagent.tenant_quotas import QuotaLedger


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    duration_ms: int
    token_reservation: int
    dependencies: tuple[str, ...] = ()
    priority: int = 0
    deadline_ms: int | None = None

    def __post_init__(self) -> None:
        if not self.task_id or not isinstance(self.task_id, str):
            raise ValueError("task_id must be a non-empty string")
        if type(self.duration_ms) is not int or self.duration_ms <= 0:
            raise ValueError("duration_ms must be a positive integer")
        if type(self.token_reservation) is not int or self.token_reservation < 0:
            raise ValueError("token_reservation must be a non-negative integer")
        if type(self.priority) is not int:
            raise ValueError("priority must be an integer")
        if self.deadline_ms is not None and (type(self.deadline_ms) is not int or
                                             self.deadline_ms < 0):
            raise ValueError("deadline_ms must be a non-negative integer")
        if (len(set(self.dependencies)) != len(self.dependencies) or
                self.task_id in self.dependencies):
            raise ValueError("dependencies must be unique and cannot include the task itself")


@dataclass(frozen=True)
class ResourceBudget:
    max_tokens: int
    max_time_ms: int
    max_workers: int

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 0 for value in
               (self.max_tokens, self.max_time_ms, self.max_workers)):
            raise ValueError("budget limits must be non-negative integers")
        if self.max_workers == 0:
            raise ValueError("max_workers must be positive")


@dataclass(frozen=True)
class SchedulingPolicy:
    priority_order: str = "higher_first"
    reject_missed_deadlines: bool = True
    cancel_on_budget_exhaustion: bool = False

    def __post_init__(self) -> None:
        if self.priority_order not in ("higher_first", "lower_first"):
            raise ValueError("priority_order must be higher_first or lower_first")
        if type(self.reject_missed_deadlines) is not bool or type(
                self.cancel_on_budget_exhaustion) is not bool:
            raise ValueError("policy flags must be booleans")


@dataclass(frozen=True)
class ScheduleResult:
    events: tuple[dict[str, Any], ...]
    tasks: tuple[dict[str, Any], ...]
    metrics: dict[str, int | float]

    def to_dict(self) -> dict[str, Any]:
        return {"events": list(self.events), "tasks": list(self.tasks),
                "metrics": self.metrics}

    def canonical_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")) + "\n"


def _validate_graph(tasks: tuple[TaskSpec, ...]) -> dict[str, TaskSpec]:
    indexed = {task.task_id: task for task in tasks}
    if not tasks or len(indexed) != len(tasks):
        raise ValueError("tasks must be non-empty and have unique ids")
    for task in tasks:
        missing = set(task.dependencies) - indexed.keys()
        if missing:
            raise ValueError(f"task {task.task_id} has unknown dependencies: {sorted(missing)}")
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(task_id: str) -> None:
        if task_id in visiting:
            raise ValueError("task dependencies contain a cycle")
        if task_id in visited:
            return
        visiting.add(task_id)
        for dependency in sorted(indexed[task_id].dependencies):
            visit(dependency)
        visiting.remove(task_id)
        visited.add(task_id)

    for task_id in sorted(indexed):
        visit(task_id)
    return indexed


def simulate(tasks: tuple[TaskSpec, ...] | list[TaskSpec], budget: ResourceBudget,
             policy: SchedulingPolicy | None = None, *, seed: int = 0,
             cancelled: tuple[str, ...] = (), quota_ledger: QuotaLedger | None = None,
             tenant_id: str = "default") -> ScheduleResult:
    """Simulate task execution using stable logical time and stable tie-breaking."""
    if policy is None:
        policy = SchedulingPolicy()
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    indexed = _validate_graph(tuple(tasks))
    if len(set(cancelled)) != len(cancelled) or set(cancelled) - indexed.keys():
        raise ValueError("cancelled must contain unique known task ids")
    events: list[dict[str, Any]] = []
    states: dict[str, str] = {task_id: "pending" for task_id in indexed}
    records: dict[str, dict[str, Any]] = {}
    running: list[tuple[int, str, int, int | None]] = []
    ready: list[tuple[int, int, str]] = []
    remaining = {task_id: set(task.dependencies) for task_id, task in indexed.items()}
    dependents: dict[str, list[str]] = {task_id: [] for task_id in indexed}
    for task in indexed.values():
        for dependency in task.dependencies:
            dependents[dependency].append(task.task_id)
    for values in dependents.values():
        values.sort()
    priority_sign = -1 if policy.priority_order == "higher_first" else 1
    now = 0
    reserved_tokens = completed_tokens = 0
    peak_workers = 0

    def emit(event_type: str, task_id: str, **details: Any) -> None:
        events.append({"sequence": len(events), "time_ms": now, "type": event_type,
                       "task_id": task_id, **details})

    def enqueue_ready() -> None:
        for task_id in sorted(indexed):
            if states[task_id] == "pending" and not remaining[task_id]:
                task = indexed[task_id]
                heapq.heappush(ready, (priority_sign * task.priority,
                                       task.deadline_ms if task.deadline_ms is not None else 2**63,
                                       task_id))
                states[task_id] = "queued"
                emit("ready", task_id, priority=task.priority, deadline_ms=task.deadline_ms)

    enqueue_ready()
    while ready or running:
        while ready and len(running) < budget.max_workers:
            _, _, task_id = heapq.heappop(ready)
            task = indexed[task_id]
            if task_id in cancelled:
                states[task_id] = "cancelled"
                emit("cancellation", task_id, reason="requested")
                continue
            if task.token_reservation > budget.max_tokens - reserved_tokens - completed_tokens:
                states[task_id] = "deferred"
                emit("budget_exhaustion", task_id, reason="token_budget",
                     requested_tokens=task.token_reservation,
                     available_tokens=budget.max_tokens - reserved_tokens - completed_tokens)
                continue
            quota_admission = None
            if now + task.duration_ms > budget.max_time_ms:
                states[task_id] = "deferred"
                emit("deferral", task_id, reason="run_deadline", finish_ms=now + task.duration_ms)
                continue
            if (policy.reject_missed_deadlines and task.deadline_ms is not None and
                    now + task.duration_ms > task.deadline_ms):
                states[task_id] = "deferred"
                emit("deferral", task_id, reason="task_deadline", finish_ms=now + task.duration_ms)
                continue
            if quota_ledger is not None:
                quota_admission = quota_ledger.reserve(
                    tenant_id, task_id, task.token_reservation, f"schedule:{seed}:{task_id}")
                if not quota_admission.admitted:
                    states[task_id] = "deferred"
                    emit("budget_exhaustion", task_id, reason="tenant_quota")
                    continue
            reserved_tokens += task.token_reservation
            finish = now + task.duration_ms
            heapq.heappush(running, (finish, task_id, task.token_reservation,
                                     quota_admission.fence if quota_admission else None))
            states[task_id] = "running"
            records[task_id] = {"task_id": task_id, "status": "running", "start_ms": now,
                                "finish_ms": finish, "token_reservation": task.token_reservation}
            peak_workers = max(peak_workers, len(running))
            emit("admission", task_id, finish_ms=finish,
                 reserved_tokens=task.token_reservation, worker_count=len(running))
        if not running:
            # Tasks downstream of a deferred or cancelled prerequisite cannot run.
            for task_id in sorted(indexed):
                if states[task_id] == "pending" and any(
                        states[dependency] in ("deferred", "cancelled", "blocked")
                        for dependency in indexed[task_id].dependencies):
                    states[task_id] = "blocked"
                    emit("deferral", task_id, reason="dependency_unavailable")
            enqueue_ready()
            if not ready:
                break
            continue
        now = running[0][0]
        completed: list[tuple[int, str, int, int | None]] = []
        while running and running[0][0] == now:
            completed.append(heapq.heappop(running))
        for finish, task_id, tokens, fence in completed:
            reserved_tokens -= tokens
            completed_tokens += tokens
            if quota_ledger is not None:
                quota_ledger.commit(tenant_id, task_id, fence, tokens,
                                    f"schedule-commit:{seed}:{task_id}")
            states[task_id] = "completed"
            records[task_id]["status"] = "completed"
            emit("completion", task_id, finish_ms=finish, tokens=tokens)
            for dependent in dependents[task_id]:
                remaining[dependent].discard(task_id)
        enqueue_ready()
    for task_id in sorted(indexed):
        if states[task_id] in ("pending", "queued"):
            states[task_id] = "blocked"
            emit("deferral", task_id, reason="dependency_unavailable")
        records.setdefault(task_id, {"task_id": task_id, "status": states[task_id],
                                     "token_reservation": indexed[task_id].token_reservation})
    busy_ms = sum(record.get("finish_ms", 0) - record.get("start_ms", 0)
                  for record in records.values() if record["status"] == "completed")
    makespan = max((event["time_ms"] for event in events), default=0)
    metrics = {"makespan_ms": makespan, "completed_tasks": sum(
        state == "completed" for state in states.values()), "worker_capacity": budget.max_workers,
        "peak_workers": peak_workers, "busy_worker_ms": busy_ms,
        "worker_utilization": round(busy_ms / (makespan * budget.max_workers), 8)
        if makespan else 0.0, "reserved_tokens_peak": max(
            (event.get("reserved_tokens", 0) for event in events if event["type"] == "admission"),
            default=0), "tokens_committed": completed_tokens,
        "token_budget": budget.max_tokens}
    return ScheduleResult(tuple(events), tuple(records[key] for key in sorted(records)), metrics)


def load_spec(path: str | Path) -> tuple[list[TaskSpec], ResourceBudget, SchedulingPolicy, int,
                                         tuple[str, ...]]:
    """Load and validate a JSON simulation specification."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        tasks = [TaskSpec(task_id=item["task_id"], duration_ms=item["duration_ms"],
                          token_reservation=item["token_reservation"],
                          dependencies=tuple(item.get("dependencies", ())),
                          priority=item.get("priority", 0), deadline_ms=item.get("deadline_ms"))
                 for item in raw["tasks"]]
        budget = ResourceBudget(**raw["budget"])
        policy = SchedulingPolicy(**raw.get("policy", {}))
        seed = raw.get("seed", 0)
        cancelled = tuple(raw.get("cancelled", ()))
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("invalid scheduler specification") from error
    _validate_graph(tuple(tasks))
    return tasks, budget, policy, seed, cancelled


def simulate_file(path: str | Path) -> ScheduleResult:
    tasks, budget, policy, seed, cancelled = load_spec(path)
    return simulate(tasks, budget, policy, seed=seed, cancelled=cancelled)
