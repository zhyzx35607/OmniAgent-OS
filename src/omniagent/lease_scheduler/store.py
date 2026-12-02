"""Atomic in-memory reference implementation of the scheduler storage contract."""

from __future__ import annotations

from threading import RLock
from typing import Any, Protocol

from .model import Completion, Lease, Task


class LeaseStore(Protocol):
    def submit(self, task: Task) -> None: ...
    def claim(self, worker_id: str, now: float, duration: float) -> Lease | None: ...
    def renew(self, lease: Lease, now: float, duration: float) -> Lease | None: ...
    def complete(self, lease: Lease, now: float, result: Any) -> Completion | None: ...
    def state(self, task_id: str, now: float) -> tuple[str, Lease | None, Completion | None]: ...


class InMemoryLeaseStore:
    """Thread-safe store; each ownership transition is serialized under one lock."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._tasks: dict[str, Task] = {}
        self._leases: dict[str, Lease] = {}
        self._fences: dict[str, int] = {}
        self._completions: dict[str, Completion] = {}

    def submit(self, task: Task) -> None:
        with self._lock:
            if task.task_id in self._tasks:
                raise ValueError("task already exists")
            self._tasks[task.task_id] = task
            self._fences[task.task_id] = 0

    def claim(self, worker_id: str, now: float, duration: float) -> Lease | None:
        with self._lock:
            for task_id in sorted(self._tasks):
                if task_id in self._completions:
                    continue
                old = self._leases.get(task_id)
                if old is not None and old.expires_at > now:
                    continue
                token = self._fences[task_id] + 1
                lease = Lease(task_id, worker_id, token, now + duration)
                self._leases[task_id] = lease
                self._fences[task_id] = token
                return lease
            return None

    def renew(self, lease: Lease, now: float, duration: float) -> Lease | None:
        with self._lock:
            current = self._leases.get(lease.task_id)
            if current != lease or current.expires_at <= now:
                return None
            renewed = Lease(lease.task_id, lease.worker_id, lease.fencing_token, now + duration)
            self._leases[lease.task_id] = renewed
            return renewed

    def complete(self, lease: Lease, now: float, result: Any) -> Completion | None:
        with self._lock:
            current = self._leases.get(lease.task_id)
            if current != lease or current.expires_at <= now or lease.task_id in self._completions:
                return None
            completion = Completion(
                lease.task_id, lease.worker_id, lease.fencing_token, result, now
            )
            self._completions[lease.task_id] = completion
            del self._leases[lease.task_id]
            return completion

    def state(self, task_id: str, now: float) -> tuple[str, Lease | None, Completion | None]:
        with self._lock:
            if task_id not in self._tasks:
                raise KeyError(task_id)
            completion = self._completions.get(task_id)
            lease = self._leases.get(task_id)
            if completion is not None:
                return "completed", None, completion
            if lease is not None and lease.expires_at > now:
                return "leased", lease, None
            return "pending", lease, None
