"""Lease acquisition and fenced result commits with injectable time."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from .model import Completion, Lease, Task
from .store import LeaseStore


class Scheduler:
    def __init__(
        self,
        log: LeaseStore,
        *,
        lease_seconds: float = 30.0,
        clock: Callable[[], float] = time.time,
    ):
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        self.log, self.lease_seconds, self.clock = log, lease_seconds, clock

    @property
    def state(self) -> dict[str, Any]:
        return self.log.replay()

    def submit(self, task_id: str, payload: dict[str, Any]) -> Task:
        task = Task(task_id, payload, self.clock())

        def submit_event(state: dict[str, Any]):
            if task_id in state["tasks"]:
                raise ValueError("task already exists")
            return [
                (
                    "task.submitted",
                    {
                        "task_id": task.task_id,
                        "payload": task.payload,
                        "submitted_at": task.submitted_at,
                    },
                )
            ], task

        return self.log.transact(submit_event)

    def poll(self, worker_id: str) -> Lease | None:
        now = self.clock()
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be a non-empty string")

        def acquire(state: dict[str, Any]):
            events = [("worker.seen", {"worker_id": worker_id, "last_seen": now})]
            for task_id, lease in sorted(state["leases"].items()):
                if lease["expires_at"] <= now:
                    events.append(("lease.expired", {"task_id": task_id, "at": now}))
                    state["tasks"][task_id]["status"] = "pending"
            occupied = set(state["leases"]) - {
                data["task_id"] for kind, data in events if kind == "lease.expired"
            }
            for task_id, task in sorted(state["tasks"].items()):
                if task["status"] == "pending" and task_id not in occupied:
                    fence = state["fences"].get(task_id, 0) + 1
                    lease = Lease(task_id, worker_id, fence, now + self.lease_seconds)
                    events.append(
                        (
                            "lease.assigned",
                            {
                                "task_id": task_id,
                                "worker_id": worker_id,
                                "fence": fence,
                                "expires_at": lease.expires_at,
                            },
                        )
                    )
                    return events, lease
            return events, None

        return self.log.transact(acquire)

    def renew(self, task_id: str, worker_id: str, fence: int) -> Lease | None:
        now = self.clock()

        def renew_lease(state: dict[str, Any]):
            lease = state["leases"].get(task_id)
            if (
                lease is None
                or lease["worker_id"] != worker_id
                or lease["fence"] != fence
                or lease["expires_at"] <= now
            ):
                return [], None
            renewed = Lease(task_id, worker_id, fence, now + self.lease_seconds)
            return [
                (
                    "lease.renewed",
                    {
                        "task_id": task_id,
                        "worker_id": worker_id,
                        "fence": fence,
                        "expires_at": renewed.expires_at,
                    },
                )
            ], renewed

        return self.log.transact(renew_lease)

    def release(self, task_id: str, worker_id: str, fence: int) -> bool:
        now = self.clock()

        def release_lease(state: dict[str, Any]):
            lease = state["leases"].get(task_id)
            if (
                lease is None
                or lease["worker_id"] != worker_id
                or lease["fence"] != fence
                or lease["expires_at"] <= now
            ):
                return [], False
            return [
                (
                    "lease.released",
                    {"task_id": task_id, "worker_id": worker_id, "fence": fence, "at": now},
                )
            ], True

        return self.log.transact(release_lease)

    def complete(self, task_id: str, worker_id: str, fence: int, result: Any) -> bool:
        now = self.clock()

        def commit(state: dict[str, Any]):
            prior = state["completions"].get(task_id)
            if prior is not None:
                return [], (prior["worker_id"], prior["fence"], prior["result"]) == (
                    worker_id,
                    fence,
                    result,
                )
            lease = state["leases"].get(task_id)
            if (
                lease is None
                or lease["worker_id"] != worker_id
                or lease["fence"] != fence
                or lease["expires_at"] <= now
            ):
                return [], False
            completion = Completion(task_id, worker_id, fence, result, now)
            return [
                (
                    "task.completed",
                    {
                        "task_id": task_id,
                        "worker_id": worker_id,
                        "fence": fence,
                        "result": result,
                        "completed_at": completion.completed_at,
                    },
                )
            ], True

        return self.log.transact(commit)
