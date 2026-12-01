"""Atomic persistence contract and deterministic in-memory implementation."""

from __future__ import annotations

from threading import RLock
from typing import Protocol

from .models import Completion, Lease, Task, WorkerHeartbeat


class Persistence(Protocol):
    def add_task(self, task: Task) -> None: ...
    def get_task(self, task_id: str) -> Task | None: ...
    def get_lease(self, task_id: str) -> Lease | None: ...
    def heartbeat(self, record: WorkerHeartbeat) -> None: ...
    def acquire(self, task_id: str, worker_id: str, expires_at: float) -> Lease | None: ...
    def renew(
        self, task_id: str, worker_id: str, fence: int, expires_at: float, now: float
    ) -> Lease | None: ...
    def complete(self, completion: Completion, now: float) -> bool: ...
    def completion(self, task_id: str) -> Completion | None: ...
    def expire(self, task_id: str, now: float) -> bool: ...


class InMemoryExecutionStore:
    """Thread-safe store whose state transitions are performed under one lock."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._tasks: dict[str, Task] = {}
        self._leases: dict[str, Lease] = {}
        self._heartbeats: dict[str, WorkerHeartbeat] = {}
        self._completions: dict[str, Completion] = {}

    def add_task(self, task: Task) -> None:
        with self._lock:
            existing = self._tasks.get(task.task_id)
            if existing and existing != task:
                raise ValueError(f"task {task.task_id} already exists")
            self._tasks.setdefault(task.task_id, task)

    def get_task(self, task_id: str) -> Task | None:
        with self._lock:
            return self._tasks.get(task_id)

    def get_lease(self, task_id: str) -> Lease | None:
        with self._lock:
            return self._leases.get(task_id)

    def heartbeat(self, record: WorkerHeartbeat) -> None:
        with self._lock:
            previous = self._heartbeats.get(record.worker_id)
            if previous is None or record.observed_at >= previous.observed_at:
                self._heartbeats[record.worker_id] = record

    def acquire(self, task_id: str, worker_id: str, expires_at: float) -> Lease | None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.status == "completed":
                return None
            current = self._leases.get(task_id)
            if current and task.status == "leased":
                return None
            lease = Lease(task_id, worker_id, task.fence + 1, expires_at, task.idempotency_key)
            self._leases[task_id] = lease
            self._tasks[task_id] = Task(task.task_id, task.payload, task.idempotency_key,
                                        "leased", task.attempts + 1, lease.fence)
            return lease

    def renew(
        self, task_id: str, worker_id: str, fence: int, expires_at: float, now: float
    ) -> Lease | None:
        with self._lock:
            lease = self._leases.get(task_id)
            if (
                not lease
                or lease.worker_id != worker_id
                or lease.fence != fence
                or lease.expires_at <= now
            ):
                return None
            renewed = Lease(task_id, worker_id, fence, expires_at, lease.idempotency_key)
            self._leases[task_id] = renewed
            return renewed

    def expire(self, task_id: str, now: float) -> bool:
        with self._lock:
            lease = self._leases.get(task_id)
            task = self._tasks.get(task_id)
            if not lease or not task or lease.expires_at > now or task.status != "leased":
                return False
            self._leases.pop(task_id)
            self._tasks[task_id] = Task(task.task_id, task.payload, task.idempotency_key,
                                        "pending", task.attempts, task.fence)
            return True

    def complete(self, completion: Completion, now: float) -> bool:
        with self._lock:
            existing = self._completions.get(completion.task_id)
            if existing:
                return (
                    existing.idempotency_key == completion.idempotency_key
                    and existing.worker_id == completion.worker_id
                    and existing.fence == completion.fence
                    and existing.result == completion.result
                )
            task = self._tasks.get(completion.task_id)
            lease = self._leases.get(completion.task_id)
            if (
                task is None
                or lease is None
                or task.status != "leased"
                or lease.expires_at <= now
                or lease.worker_id != completion.worker_id
                or lease.fence != completion.fence
                or lease.idempotency_key != completion.idempotency_key
            ):
                return False
            self._completions[completion.task_id] = completion
            self._tasks[completion.task_id] = Task(task.task_id, task.payload, task.idempotency_key,
                                                  "completed", task.attempts, task.fence)
            self._leases.pop(completion.task_id, None)
            return True

    def completion(self, task_id: str) -> Completion | None:
        with self._lock:
            return self._completions.get(task_id)
