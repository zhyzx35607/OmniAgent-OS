"""Lease lifecycle operations and execution-boundary commit validation."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from .model import Lease, Task
from .store import LeaseStore, SQLiteLeaseStore


class LeaseCoordinator:
    def __init__(
        self,
        store: LeaseStore,
        *,
        lease_seconds: float = 30.0,
        max_lease_seconds: float | None = None,
        clock: Callable[[], float] = time.time,
    ):
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        if max_lease_seconds is not None and max_lease_seconds < lease_seconds:
            raise ValueError("max_lease_seconds must be at least lease_seconds")
        if max_lease_seconds is not None and max_lease_seconds <= 0:
            raise ValueError("max_lease_seconds must be positive")
        self.store = store
        self.lease_seconds = lease_seconds
        self.max_lease_seconds = (
            max_lease_seconds if max_lease_seconds is not None else lease_seconds
        )
        self.clock = clock

    def submit(self, task_id: str, payload: dict[str, Any]) -> Task:
        task = Task(task_id, payload, self.clock())

        def insert(db):
            db.execute(
                "INSERT INTO tasks(task_id,payload,created_at,status) VALUES(?,?,?,'pending')",
                (task.task_id, self.store.encode(task.payload), task.created_at),
            )
            db.execute("INSERT INTO task_fences(task_id,fence) VALUES(?,0)", (task.task_id,))
            return task

        return self.store.transaction(insert)

    def acquire(self, worker_id: str, request_id: str | None = None) -> Lease | None:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be a non-empty string")
        if request_id is not None and (not isinstance(request_id, str) or not request_id.strip()):
            raise ValueError("request_id must be a non-empty string")
        now = self.clock()

        def claim(db):
            if request_id is not None:
                prior = db.execute(
                    "SELECT task_id,fence,worker_id FROM lease_requests WHERE request_id=?",
                    (request_id,),
                ).fetchone()
                if prior is not None:
                    # A request id identifies one delivery by one worker. Reusing it
                    # cannot silently claim another task or impersonate its owner.
                    if prior["worker_id"] != worker_id:
                        return None
                    if prior["task_id"] is None:
                        return None
                    row = db.execute(
                        "SELECT * FROM leases WHERE task_id=? AND fence=? AND worker_id=? "
                        "AND expires_at>?",
                        (prior["task_id"], prior["fence"], worker_id, now),
                    ).fetchone()
                    return self.store.lease(row)

            db.execute(
                "UPDATE tasks SET status='pending' WHERE status='leased' AND task_id IN "
                "(SELECT task_id FROM leases WHERE expires_at<=?)",
                (now,),
            )
            db.execute("DELETE FROM leases WHERE expires_at<=?", (now,))
            task = db.execute(
                "SELECT task_id FROM tasks WHERE status='pending' ORDER BY task_id LIMIT 1"
            ).fetchone()
            if task is None:
                if request_id is not None:
                    db.execute(
                        "INSERT INTO lease_requests(request_id,task_id,fence,worker_id) "
                        "VALUES(?,NULL,NULL,?)",
                        (request_id, worker_id),
                    )
                return None
            task_id = task["task_id"]
            fence = db.execute(
                "UPDATE task_fences SET fence=fence+1 WHERE task_id=? RETURNING fence", (task_id,)
            ).fetchone()["fence"]
            lease = Lease(task_id, worker_id, fence, now, now + self.lease_seconds)
            db.execute(
                "INSERT INTO leases VALUES(?,?,?,?,?)",
                (task_id, worker_id, fence, lease.acquired_at, lease.expires_at),
            )
            db.execute("UPDATE tasks SET status='leased' WHERE task_id=?", (task_id,))
            if request_id is not None:
                db.execute(
                    "INSERT INTO lease_requests(request_id,task_id,fence,worker_id) "
                    "VALUES(?,?,?,?)", (request_id, task_id, fence, worker_id)
                )
            return lease

        return self.store.transaction(claim)

    def renew(self, task_id: str, worker_id: str, fence: int) -> Lease | None:
        now = self.clock()

        def extend(db):
            row = db.execute(
                "SELECT * FROM leases WHERE task_id=? AND worker_id=? AND fence=? AND expires_at>?",
                (task_id, worker_id, fence, now),
            ).fetchone()
            if row is None:
                return None
            expiry = min(now + self.lease_seconds, row["expires_at"] + self.max_lease_seconds)
            db.execute(
                "UPDATE leases SET expires_at=? WHERE task_id=? AND fence=?",
                (expiry, task_id, fence),
            )
            return Lease(task_id, worker_id, fence, row["acquired_at"], expiry)

        return self.store.transaction(extend)

    def release(self, task_id: str, worker_id: str, fence: int) -> bool:
        now = self.clock()

        def relinquish(db):
            row = db.execute(
                "SELECT 1 FROM leases WHERE task_id=? AND worker_id=? AND fence=? AND expires_at>?",
                (task_id, worker_id, fence, now),
            ).fetchone()
            if row is None:
                return False
            db.execute("DELETE FROM leases WHERE task_id=?", (task_id,))
            db.execute("UPDATE tasks SET status='pending' WHERE task_id=?", (task_id,))
            return True

        return self.store.transaction(relinquish)

    def validate_commit(self, task_id: str, worker_id: str, fence: int) -> bool:
        now = self.clock()

        def validate(db):
            return db.execute(
                "SELECT 1 FROM leases l JOIN tasks t USING(task_id) "
                "WHERE l.task_id=? AND l.worker_id=? AND l.fence=? AND l.expires_at>? "
                "AND t.status='leased'",
                (task_id, worker_id, fence, now),
            ).fetchone() is not None

        return self.store.transaction(validate)

    def commit(self, task_id: str, worker_id: str, fence: int, result: Any) -> bool:
        now = self.clock()
        encoded = self.store.encode(result)

        def store_result(db):
            prior = db.execute("SELECT * FROM completions WHERE task_id=?", (task_id,)).fetchone()
            if prior is not None:
                return (prior["worker_id"], prior["fence"], prior["result"]) == (
                    worker_id,
                    fence,
                    encoded,
                )
            valid = db.execute(
                "SELECT 1 FROM leases WHERE task_id=? AND worker_id=? AND fence=? AND expires_at>?",
                (task_id, worker_id, fence, now),
            ).fetchone()
            if valid is None:
                return False
            db.execute(
                "INSERT INTO completions VALUES(?,?,?,?,?)",
                (task_id, worker_id, fence, encoded, now),
            )
            db.execute("DELETE FROM leases WHERE task_id=?", (task_id,))
            db.execute("UPDATE tasks SET status='completed' WHERE task_id=?", (task_id,))
            return True

        return self.store.transaction(store_result)


def sqlite_coordinator(path: str, **options: Any) -> LeaseCoordinator:
    """Convenience constructor for the standard durable backend."""
    return LeaseCoordinator(SQLiteLeaseStore(path), **options)
