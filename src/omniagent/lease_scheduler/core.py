"""Scheduler API and worker-side lease-loss handling."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from .model import Completion, Lease, Task, validate_duration
from .store import LeaseStore


class LeaseLost(RuntimeError):
    """Raised when a worker cannot renew or commit with its current lease."""


class LeaseScheduler:
    def __init__(
        self,
        store: LeaseStore,
        *,
        lease_seconds: float = 30,
        max_lease_seconds: float = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        validate_duration(lease_seconds, max_lease_seconds)
        self.store = store
        self.lease_seconds = lease_seconds
        self.max_lease_seconds = max_lease_seconds
        self.clock = clock

    def submit(self, task_id: str, payload: Any) -> Task:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id must be non-empty")
        task = Task(task_id, payload)
        self.store.submit(task)
        return task

    def claim(self, worker_id: str, *, lease_seconds: float | None = None) -> Lease | None:
        duration = self.lease_seconds if lease_seconds is None else lease_seconds
        validate_duration(duration, self.max_lease_seconds)
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty")
        return self.store.claim(worker_id, self.clock(), duration)

    def renew(self, lease: Lease, *, lease_seconds: float | None = None) -> Lease:
        duration = self.lease_seconds if lease_seconds is None else lease_seconds
        validate_duration(duration, self.max_lease_seconds)
        renewed = self.store.renew(lease, self.clock(), duration)
        if renewed is None:
            raise LeaseLost(f"lease lost for task {lease.task_id}")
        return renewed

    def complete(self, lease: Lease, result: Any) -> Completion:
        completion = self.store.complete(lease, self.clock(), result)
        if completion is None:
            raise LeaseLost(f"lease lost for task {lease.task_id}; result rejected")
        return completion

    def state(self, task_id: str) -> tuple[str, Lease | None, Completion | None]:
        return self.store.state(task_id, self.clock())


class Worker:
    """Small execution boundary that makes lease loss explicit to callers."""

    def __init__(self, scheduler: LeaseScheduler, worker_id: str) -> None:
        self.scheduler, self.worker_id = scheduler, worker_id

    def execute(self, lease: Lease, operation: Callable[[Any], Any], payload: Any) -> Completion:
        if lease.worker_id != self.worker_id:
            raise LeaseLost("lease belongs to another worker")
        return self.scheduler.complete(lease, operation(payload))
