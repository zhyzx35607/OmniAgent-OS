"""Lease acquisition and fenced result commits with injectable time."""

from __future__ import annotations

import math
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
        max_lease_seconds: float | None = None,
        clock: Callable[[], float] = time.time,
    ):
        if (
            not isinstance(lease_seconds, (int, float))
            or isinstance(lease_seconds, bool)
            or not math.isfinite(lease_seconds)
            or lease_seconds <= 0
        ):
            raise ValueError("lease_seconds must be positive")
        if max_lease_seconds is not None and (
            not isinstance(max_lease_seconds, (int, float))
            or isinstance(max_lease_seconds, bool)
            or not math.isfinite(max_lease_seconds)
            or max_lease_seconds < lease_seconds
        ):
            raise ValueError("max_lease_seconds must be at least lease_seconds")
        self.log, self.lease_seconds, self.clock = log, lease_seconds, clock
        self.max_lease_seconds = (
            max_lease_seconds if max_lease_seconds is not None else lease_seconds
        )

    @property
    def state(self) -> dict[str, Any]:
        return self.log.replay()

    def submit(self, task_id: str, payload: dict[str, Any], run_id: str = "default") -> Task:
        """Persist a task under its agent run identity (default keeps legacy callers valid)."""
        now = self.clock()
        if not isinstance(now, (int, float)) or isinstance(now, bool) or not math.isfinite(now):
            raise ValueError("clock must return a finite number")
        task = Task(task_id, payload, now, run_id)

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
                        "run_id": task.run_id,
                    },
                )
            ], task

        return self.log.transact(submit_event)

    def poll(self, worker_id: str, request_id: str | None = None) -> Lease | None:
        now = self.clock()
        if not isinstance(now, (int, float)) or isinstance(now, bool) or not math.isfinite(now):
            raise ValueError("clock must return a finite number")
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be a non-empty string")
        if request_id is not None and (not isinstance(request_id, str) or not request_id.strip()):
            raise ValueError("request_id must be a non-empty string")

        def acquire(state: dict[str, Any]):
            if request_id is not None:
                prior = state["requests"].get(request_id)
                if prior is not None:
                    if prior["worker_id"] != worker_id:
                        return [], None
                    lease = state["leases"].get(prior["task_id"])
                    if lease is not None and lease["fence"] == prior["fence"]:
                        return [], Lease(
                            lease["task_id"],
                            lease["worker_id"],
                            lease["fence"],
                            prior.get("acquired_at", lease.get("acquired_at", now)),
                            lease["expires_at"],
                            lease.get("run_id", "default"),
                        )
                    return [], None
            events = [("worker.seen", {"worker_id": worker_id, "last_seen": now})]
            for task_id, lease in sorted(state["leases"].items()):
                if lease["expires_at"] <= now:
                    events.append(("lease.expired", {**lease, "at": now}))
                    state["tasks"][task_id]["status"] = "pending"
            occupied = set(state["leases"]) - {
                data["task_id"] for kind, data in events if kind == "lease.expired"
            }
            for task_id, task in sorted(state["tasks"].items()):
                if task["status"] == "pending" and task_id not in occupied:
                    fence = state["fences"].get(task_id, 0) + 1
                    lease = Lease(
                        task_id, worker_id, fence, now,
                        now + self.lease_seconds, task["run_id"]
                    )
                    events.append(
                        (
                            "lease.assigned",
                            {
                                "task_id": task_id,
                                "worker_id": worker_id,
                                "fence": fence,
                                "expires_at": lease.expires_at,
                                "run_id": lease.run_id,
                            },
                        )
                    )
                    if request_id is not None:
                        events.append(
                            (
                                "request.bound",
                                {
                                    "request_id": request_id,
                                    "task_id": task_id,
                                    "fence": fence,
                                    "worker_id": worker_id,
                                    "acquired_at": now,
                                },
                            )
                        )
                    return events, lease
            return events, None

        return self.log.transact(acquire)

    def acquire(self, worker_id: str) -> Lease | None:
        """Acquire the next pending task, reclaiming expired ownership first."""
        return self.poll(worker_id)

    def expire(self, task_id: str) -> bool:
        """Expire a task's lease when its deadline has passed."""
        now = self.clock()
        if not isinstance(now, (int, float)) or isinstance(now, bool) or not math.isfinite(now):
            raise ValueError("clock must return a finite number")

        def expire_lease(state: dict[str, Any]):
            lease = state["leases"].get(task_id)
            if lease is None or lease["expires_at"] > now:
                return [], False
            return [("lease.expired", {**lease, "at": now})], True

        return self.log.transact(expire_lease)

    def reassign(self, task_id: str, worker_id: str) -> Lease | None:
        """Atomically reclaim an expired task for a named worker."""
        now = self.clock()
        if not isinstance(now, (int, float)) or isinstance(now, bool) or not math.isfinite(now):
            raise ValueError("clock must return a finite number")

        def reassign_lease(state: dict[str, Any]):
            if not isinstance(worker_id, str) or not worker_id.strip():
                raise ValueError("worker_id must be a non-empty string")
            task = state["tasks"].get(task_id)
            if task is None or task["status"] == "completed":
                return [], None
            events = []
            old = state["leases"].get(task_id)
            if old is not None:
                if old["expires_at"] > now:
                    return [], None
                events.append(("lease.expired", {**old, "at": now}))
            elif task["status"] != "pending":
                return [], None
            fence = state["fences"].get(task_id, 0) + 1
            lease = Lease(
                task_id, worker_id, fence, now, now + self.lease_seconds, task["run_id"]
            )
            events.append(("worker.seen", {"worker_id": worker_id, "last_seen": now}))
            events.append(
                (
                    "lease.assigned",
                    {
                        "task_id": task_id,
                        "worker_id": worker_id,
                        "fence": fence,
                        "expires_at": lease.expires_at,
                        "run_id": lease.run_id,
                    },
                )
            )
            return events, lease

        return self.log.transact(reassign_lease)

    def renew(self, task_id: str, worker_id: str, fence: int) -> Lease | None:
        now = self.clock()
        if not isinstance(now, (int, float)) or isinstance(now, bool) or not math.isfinite(now):
            raise ValueError("clock must return a finite number")

        def renew_lease(state: dict[str, Any]):
            lease = state["leases"].get(task_id)
            if (
                lease is None
                or lease["worker_id"] != worker_id
                or lease["fence"] != fence
                or lease["expires_at"] <= now
            ):
                return [], None
            renewed = Lease(
                task_id,
                worker_id,
                fence,
                lease.get("acquired_at", now),
                min(now + self.lease_seconds, lease["expires_at"] + self.max_lease_seconds),
                lease.get("run_id", "default"),
            )
            return [
                (
                    "lease.renewed",
                    {
                        "task_id": task_id,
                        "worker_id": worker_id,
                        "fence": fence,
                        "expires_at": renewed.expires_at,
                        "run_id": renewed.run_id,
                    },
                )
            ], renewed

        return self.log.transact(renew_lease)

    def release(self, task_id: str, worker_id: str, fence: int) -> bool:
        """Compatibility alias for explicit revocation by the current owner."""
        return self.revoke(task_id, worker_id, fence)

    def revoke(self, task_id: str, worker_id: str, fence: int) -> bool:
        """Revoke a live lease; its next assignment receives a strictly higher fence."""
        now = self.clock()
        if not isinstance(now, (int, float)) or isinstance(now, bool) or not math.isfinite(now):
            raise ValueError("clock must return a finite number")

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
                    "lease.revoked",
                    {"task_id": task_id, "worker_id": worker_id, "fence": fence, "at": now},
                )
            ], True

        return self.log.transact(release_lease)

    def reconcile(self) -> dict[str, Any]:
        """Expire every overdue lease atomically and report deterministic state outcomes.

        The event store's transaction serializes this sweep with concurrent claims and
        commits, so a lease can only be reclaimed once. Replay itself rejects malformed
        duplicate/conflicting ownership histories instead of guessing a winner.
        """
        now = self.clock()
        if not isinstance(now, (int, float)) or isinstance(now, bool) or not math.isfinite(now):
            raise ValueError("clock must return a finite number")

        def sweep(state: dict[str, Any]):
            expired = [
                (task_id, lease)
                for task_id, lease in sorted(state["leases"].items())
                if lease["expires_at"] <= now
            ]
            events = [("lease.expired", {**lease, "at": now}) for _, lease in expired]
            outcomes = {
                "expired": [task_id for task_id, _ in expired],
                "pending": sorted(
                    task_id
                    for task_id, task in state["tasks"].items()
                    if task["status"] == "pending"
                    or task_id in {expired_id for expired_id, _ in expired}
                ),
                "completed": sorted(state["completions"]),
                "conflicts": [],
            }
            return events, outcomes

        return self.log.transact(sweep)

    def complete(self, task_id: str, worker_id: str, fence: int, result: Any) -> bool:
        now = self.clock()
        if not isinstance(now, (int, float)) or isinstance(now, bool) or not math.isfinite(now):
            raise ValueError("clock must return a finite number")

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
            completion = Completion(
                task_id, worker_id, fence, result, now, lease.get("run_id", "default")
            )
            return [
                (
                    "task.completed",
                    {
                        "task_id": task_id,
                        "worker_id": worker_id,
                        "fence": fence,
                        "result": result,
                        "completed_at": completion.completed_at,
                        "run_id": completion.run_id,
                    },
                )
            ], True

        return self.log.transact(commit)
