"""Deterministic allocation of a fixed parent budget among competing child tasks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .model import Budget, BudgetAllocator, BudgetExhausted, Reservation

Policy = Literal["priority", "round_robin"]


@dataclass(frozen=True)
class ChildTask:
    task_id: str
    scope_id: str
    request: Budget
    priority: int = 0

    def __post_init__(self) -> None:
        if not self.task_id or not self.scope_id:
            raise ValueError("task_id and scope_id must be non-empty")
        if type(self.priority) is not int:
            raise ValueError("priority must be an integer")


def allocate(
    allocator: BudgetAllocator,
    parent_id: str,
    tasks: list[ChildTask],
    *,
    policy: Policy = "priority",
) -> list[dict[str, object]]:
    """Attempt requests atomically in stable priority or round-robin order."""
    if policy not in ("priority", "round_robin"):
        raise ValueError("policy must be 'priority' or 'round_robin'")
    if parent_id not in allocator.scopes:
        raise ValueError(f"unknown parent {parent_id!r}")
    if len({task.task_id for task in tasks}) != len(tasks):
        raise ValueError("task ids must be unique")
    ordered = sorted(tasks, key=lambda task: (-task.priority, task.task_id))
    if policy == "round_robin" and ordered:
        ordered = ordered[1:] + ordered[:1]
    results = []
    for task in ordered:
        if allocator.scopes[task.scope_id].parent_id != parent_id:
            raise ValueError(f"{task.scope_id!r} is not a child of {parent_id!r}")
        try:
            reservation: Reservation = allocator.reserve(
                task.task_id, task.scope_id, task.request.to_dict()
            )
        except BudgetExhausted as error:
            results.append(
                {"task_id": task.task_id, "status": "denied", "exhaustion": error.to_dict()}
            )
        else:
            results.append(
                {
                    "task_id": task.task_id,
                    "status": "allocated",
                    "reservation_id": reservation.reservation_id,
                    "amounts": dict(reservation.amounts),
                }
            )
    return results
