"""Lease scheduler with fencing and injectable time."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from .model import Completion, Lease, Task
from .store import EventLog


class Scheduler:
    def __init__(self, log: EventLog, *, lease_seconds: float = 30.0,
                 clock: Callable[[], float] = time.time):
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        self.log, self.lease_seconds, self.clock = log, lease_seconds, clock

    @property
    def state(self) -> dict[str, Any]:
        self.log.state = self.log.replay()
        return self.log.state

    def submit(self, task_id: str, payload: dict[str, Any]) -> Task:
        task = Task(task_id, payload, self.clock())
        if task_id in self.state["tasks"]:
            raise ValueError("task already exists")
        self.log.append("task.submitted", {"task_id": task.task_id,
                                            "payload": task.payload,
                                            "submitted_at": task.submitted_at})
        return task

    def poll(self, worker_id: str) -> Lease | None:
        now = self.clock()
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be a non-empty string")
        self.log.append("worker.seen", {"worker_id": worker_id, "last_seen": now})
        state = self.state
        for task_id, lease in sorted(state["leases"].items()):
            if lease["expires_at"] <= now:
                self.log.append("lease.expired", {"task_id": task_id, "at": now})
        state = self.state
        for task_id, task in sorted(state["tasks"].items()):
            if task["status"] == "pending":
                fence = state["fences"].get(task_id, 0) + 1
                lease = Lease(task_id, worker_id, fence, now + self.lease_seconds)
                self.log.append("lease.assigned", {"task_id": task_id, "worker_id": worker_id,
                                                   "fence": fence,
                                                   "expires_at": lease.expires_at})
                return lease
        return None

    def renew(self, task_id: str, worker_id: str, fence: int) -> Lease | None:
        now, state = self.clock(), self.state
        lease = state["leases"].get(task_id)
        if (lease is None or lease["worker_id"] != worker_id or lease["fence"] != fence
                or lease["expires_at"] <= now):
            return None
        renewed = Lease(task_id, worker_id, fence, now + self.lease_seconds)
        self.log.append("lease.renewed", {"task_id": task_id, "worker_id": worker_id,
                                          "fence": fence,
                                          "expires_at": renewed.expires_at})
        return renewed

    def complete(self, task_id: str, worker_id: str, fence: int, result: Any) -> bool:
        now, state = self.clock(), self.state
        if task_id in state["completions"]:
            return False
        lease = state["leases"].get(task_id)
        if (lease is None or lease["worker_id"] != worker_id or lease["fence"] != fence
                or lease["expires_at"] <= now):
            return False
        completion = Completion(task_id, worker_id, fence, result, now)
        self.log.append("task.completed", {"task_id": task_id, "worker_id": worker_id,
                                            "fence": fence, "result": result,
                                            "completed_at": completion.completed_at})
        return True
