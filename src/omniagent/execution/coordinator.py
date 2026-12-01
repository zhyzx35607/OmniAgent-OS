"""Lease coordinator enforcing expiry and monotonically increasing fences."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .models import Completion, Lease, Task, WorkerHeartbeat
from .store import Persistence


class LeaseCoordinator:
    def __init__(self, store: Persistence, *, lease_seconds: float = 10.0) -> None:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        self.store = store
        self.lease_seconds = lease_seconds

    def submit(
        self, task_id: str, payload: dict[str, Any], idempotency_key: str | None = None
    ) -> Task:
        key = idempotency_key or hashlib.sha256(
            json.dumps([task_id, payload], sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        task = Task(task_id, payload, key)
        self.store.add_task(task)
        return self.store.get_task(task_id) or task

    def heartbeat(
        self, worker_id: str, now: float, metadata: dict[str, Any] | None = None
    ) -> WorkerHeartbeat:
        record = WorkerHeartbeat(worker_id, now, dict(metadata or {}))
        self.store.heartbeat(record)
        return record

    def acquire(self, task_id: str, worker_id: str, now: float) -> Lease | None:
        task, lease = self.store.get_task(task_id), self.store.get_lease(task_id)
        if lease and lease.expires_at <= now and task and task.status == "leased":
            # Expiry releases ownership while preserving the task's fencing high-water mark.
            self.store.expire(task_id, now)
        return self.store.acquire(task_id, worker_id, now + self.lease_seconds)

    def renew(self, task_id: str, worker_id: str, fence: int, now: float) -> Lease | None:
        return self.store.renew(task_id, worker_id, fence, now + self.lease_seconds, now)

    def complete(self, task_id: str, idempotency_key: str, worker_id: str, fence: int,
                 result: Any, now: float) -> bool:
        completion = Completion(task_id, idempotency_key, worker_id, fence, result, now)
        return self.store.complete(completion, now)
