"""Append-only deterministic task leases with replay-validated fencing."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from .model import FencingToken, Lease, Task, TaskStatus, Worker

EVENT_VERSION = 1


@dataclass
class SchedulerSnapshot:
    tasks: dict[str, Task] = field(default_factory=dict)
    leases: dict[str, Lease] = field(default_factory=dict)
    workers: dict[str, Worker] = field(default_factory=dict)
    fences: dict[str, int] = field(default_factory=dict)
    results: dict[str, Any] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    last_time: float = -math.inf

    def apply(self, event: dict[str, Any]) -> None:
        if not isinstance(event, dict) or event.get("version") != EVENT_VERSION:
            raise ValueError("unsupported event version")
        kind, data, at = event.get("type"), event.get("data"), event.get("at")
        if not isinstance(data, dict) or isinstance(at, bool) or not isinstance(at, (int, float)):
            raise ValueError("malformed event")
        if not math.isfinite(at) or at < self.last_time:
            raise ValueError("event time must be finite and monotonic")
        task_id = data.get("task_id")
        if kind == "task.submitted":
            if task_id in self.tasks:
                raise ValueError("task already exists")
            task = Task(task_id, data.get("payload"), at)
            self.tasks[task_id], self.fences[task_id] = task, 0
        elif kind == "worker.seen":
            worker_id = data.get("worker_id")
            prior = self.workers.get(worker_id)
            self.workers[worker_id] = Worker(worker_id, at, prior.claims if prior else 0)
        elif kind == "lease.claimed":
            task = self._task(task_id)
            worker = data.get("worker_id")
            if task.status != TaskStatus.PENDING or task_id in self.leases:
                raise ValueError("claim requires a pending unleased task")
            if data.get("fence") != self.fences[task_id] + 1 or worker not in self.workers:
                raise ValueError("invalid fencing token or unknown worker")
            lease = Lease(
                task_id, worker, FencingToken(task_id, data["fence"]), at, data["expires_at"]
            )
            self.fences[task_id] = lease.token.value
            self.leases[task_id] = lease
            self.tasks[task_id] = Task(
                task_id, task.payload, task.created_at, TaskStatus.LEASED, task.attempts + 1
            )
            w = self.workers[worker]
            self.workers[worker] = Worker(worker, at, w.claims + 1)
        elif kind == "lease.renewed":
            lease = self._current_lease(data, at)
            if data.get("expires_at", 0) <= lease.expires_at:
                raise ValueError("renewal must extend the lease")
            self.leases[task_id] = Lease(
                task_id, lease.worker_id, lease.token, lease.acquired_at, data["expires_at"]
            )
        elif kind in ("lease.expired", "lease.released"):
            lease = self._current_lease(data, at)
            if kind == "lease.expired" and at < lease.expires_at:
                raise ValueError("cannot expire a live lease")
            del self.leases[task_id]
            task = self.tasks[task_id]
            self.tasks[task_id] = Task(
                task_id, task.payload, task.created_at, TaskStatus.PENDING, task.attempts
            )
        elif kind == "task.completed":
            lease = self._current_lease(data, at)
            if at >= lease.expires_at:
                raise ValueError("cannot complete with an expired lease")
            self.results[task_id] = data["result"]
            del self.leases[task_id]
            task = self.tasks[task_id]
            self.tasks[task_id] = Task(
                task_id, task.payload, task.created_at, TaskStatus.COMPLETED, task.attempts
            )
        else:
            raise ValueError(f"unknown event type {kind!r}")
        self.last_time = at
        self.history.append(event)

    def _task(self, task_id: str) -> Task:
        if not isinstance(task_id, str) or task_id not in self.tasks:
            raise ValueError("unknown task")
        return self.tasks[task_id]

    def _current_lease(self, data: dict[str, Any], at: float) -> Lease:
        lease = self.leases.get(data.get("task_id"))
        if (
            lease is None
            or lease.worker_id != data.get("worker_id")
            or lease.token.value != data.get("fence")
        ):
            raise ValueError("stale or conflicting lease transition")
        if at < lease.acquired_at:
            raise ValueError("lease transition predates acquisition")
        return lease


def encode_event(kind: str, data: dict[str, Any], at: float) -> str:
    if not math.isfinite(at):
        raise ValueError("event time must be finite")
    return json.dumps(
        {"version": EVENT_VERSION, "type": kind, "at": at, "data": data},
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def replay(lines: list[str] | tuple[str, ...]) -> SchedulerSnapshot:
    snapshot = SchedulerSnapshot()
    for line in lines:
        try:
            event = json.loads(line)
        except (TypeError, json.JSONDecodeError) as error:
            raise ValueError("invalid event JSON") from error
        snapshot.apply(event)
    return snapshot


class Scheduler:
    def __init__(self, lease_seconds: float = 30.0, *, max_attempts: int | None = None):
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, (int, float))
            or not math.isfinite(lease_seconds)
            or lease_seconds <= 0
        ):
            raise ValueError("lease_seconds must be positive and finite")
        if max_attempts is not None and (
            isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1
        ):
            raise ValueError("max_attempts must be a positive integer")
        self.lease_seconds, self.max_attempts = lease_seconds, max_attempts
        self.events: list[str] = []
        self.snapshot = SchedulerSnapshot()

    def event_rows(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.events]

    def _append(self, kind: str, data: dict[str, Any], at: float) -> None:
        encoded = encode_event(kind, data, at)
        self.snapshot.apply(json.loads(encoded))
        self.events.append(encoded)

    @staticmethod
    def _now(now: float) -> float:
        if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
            raise ValueError("time must be finite")
        return now

    def submit(self, task_id: str, payload: dict[str, Any], now: float) -> Task:
        now = self._now(now)
        self._append("task.submitted", {"task_id": task_id, "payload": payload}, now)
        return self.snapshot.tasks[task_id]

    def claim(self, worker_id: str, now: float) -> Lease | None:
        now = self._now(now)
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty")
        self._expire_due(now)
        task_ids = sorted(
            task_id
            for task_id, task in self.snapshot.tasks.items()
            if task.status == TaskStatus.PENDING
            and (self.max_attempts is None or task.attempts < self.max_attempts)
        )
        if not task_ids:
            return None
        task_id = task_ids[0]
        if now < self.snapshot.last_time:
            raise ValueError("time must be monotonic")
        self._append("worker.seen", {"worker_id": worker_id}, now)
        fence = self.snapshot.fences[task_id] + 1
        self._append(
            "lease.claimed",
            {
                "task_id": task_id,
                "worker_id": worker_id,
                "fence": fence,
                "expires_at": now + self.lease_seconds,
            },
            now,
        )
        return self.snapshot.leases[task_id]

    def _expire_due(self, now: float) -> None:
        if now < self.snapshot.last_time:
            raise ValueError("time must be monotonic")
        for task_id, lease in sorted(self.snapshot.leases.items()):
            if lease.expires_at <= now:
                self._append(
                    "lease.expired",
                    {"task_id": task_id, "worker_id": lease.worker_id, "fence": lease.token.value},
                    now,
                )

    def renew(self, task_id: str, worker_id: str, fence: int, now: float) -> Lease | None:
        now = self._now(now)
        self._expire_due(now)
        lease = self.snapshot.leases.get(task_id)
        if (
            lease is None
            or lease.worker_id != worker_id
            or lease.token.value != fence
            or now >= lease.expires_at
        ):
            return None
        self._append(
            "lease.renewed",
            {
                "task_id": task_id,
                "worker_id": worker_id,
                "fence": fence,
                "expires_at": lease.expires_at + self.lease_seconds,
            },
            now,
        )
        return self.snapshot.leases[task_id]

    def release(self, task_id: str, worker_id: str, fence: int, now: float) -> bool:
        now = self._now(now)
        self._expire_due(now)
        lease = self.snapshot.leases.get(task_id)
        if lease is None or (lease.worker_id, lease.token.value) != (worker_id, fence):
            return False
        self._append(
            "lease.released", {"task_id": task_id, "worker_id": worker_id, "fence": fence}, now
        )
        return True

    def complete(self, task_id: str, worker_id: str, fence: int, result: Any, now: float) -> bool:
        now = self._now(now)
        self._expire_due(now)
        lease = self.snapshot.leases.get(task_id)
        if (
            lease is None
            or (lease.worker_id, lease.token.value) != (worker_id, fence)
            or now >= lease.expires_at
        ):
            return False
        self._append(
            "task.completed",
            {"task_id": task_id, "worker_id": worker_id, "fence": fence, "result": result},
            now,
        )
        return True

    def recover(self) -> SchedulerSnapshot:
        return replay(self.events)
