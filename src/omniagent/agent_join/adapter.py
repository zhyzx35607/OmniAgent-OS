"""Adapters from existing orchestration results to agent joins."""

from __future__ import annotations

from typing import Any

from ..orchestration import AgentResult, OrchestrationPlan
from .core import AgentJoin, Branch, BranchState, JoinPolicy, JoinResult


def join_orchestration_results(plan: OrchestrationPlan,
                               results: dict[str, AgentResult | Exception], *,
                               policy: JoinPolicy = JoinPolicy.ALL_SUCCESS,
                               quorum: int | None = None) -> JoinResult:
    """Join committed orchestration branch results in plan order."""
    plan.validate()
    join = AgentJoin([Branch(task.task_id, task.depends_on) for task in plan.tasks],
                     policy=policy, quorum=quorum)
    pending: dict[str, Any] = dict(results)
    known_ids = {task.task_id for task in plan.tasks}
    unknown = set(pending) - known_ids
    if unknown:
        raise ValueError(f"results contain unknown branches: {sorted(unknown)}")
    remaining = {task.task_id: set(task.depends_on) for task in plan.tasks}
    order = []
    ready = sorted(task_id for task_id, dependencies in remaining.items() if not dependencies)
    while ready:
        task_id = ready.pop(0)
        order.append(task_id)
        for dependent, dependencies in remaining.items():
            if task_id in dependencies:
                dependencies.remove(task_id)
                if not dependencies:
                    ready.append(dependent)
                    ready.sort()
    for task_id in order:
        value = pending.get(task_id)
        if value is None:
            continue
        if isinstance(value, Exception):
            join.record(task_id, BranchState.FAILED, error=f"{type(value).__name__}: {value}")
        elif isinstance(value, AgentResult):
            if value.ok:
                join.record(task_id, BranchState.SUCCEEDED, output=value.output)
            else:
                kind = value.error.get("type") if value.error else None
                state = BranchState.CANCELLED if kind == "cancelled" else BranchState.FAILED
                join.record(task_id, state, error=str(value.error))
        else:
            raise TypeError(f"result for {task_id!r} must be AgentResult or Exception")
    result = join.result()
    if result is None:
        join.cancel_pending()
        result = join.result()
    assert result is not None
    return result
