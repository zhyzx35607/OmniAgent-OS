"""Durable lease coordinator reconstructed from an append-only SQLite log."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any


class Coordinator:
    def __init__(self, store: str | Path, *, lease_seconds: float = 5.0, max_attempts: int = 3):
        if lease_seconds <= 0 or max_attempts < 1:
            raise ValueError("lease_seconds and max_attempts must be positive")
        self.store = Path(store)
        self.store.parent.mkdir(parents=True, exist_ok=True)
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS events ("
                "sequence INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, "
                "kind TEXT NOT NULL, timestamp REAL NOT NULL, payload TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS results ("
                "idempotency_key TEXT PRIMARY KEY, task_id TEXT NOT NULL, result TEXT NOT NULL)"
            )
        self.state = self.replay()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.store, timeout=30, isolation_level="IMMEDIATE")
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def _append(self, task_id: str, kind: str, payload: dict[str, Any]) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO events(task_id, kind, timestamp, payload) VALUES (?, ?, ?, ?)",
                (
                    task_id,
                    kind,
                    time.time(),
                    json.dumps(payload, sort_keys=True, separators=(",", ":")),
                ),
            )

    def events(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT sequence, task_id, kind, timestamp, payload FROM events ORDER BY sequence"
            ).fetchall()
        return [
            {
                "sequence": seq,
                "task_id": task,
                "kind": kind,
                "timestamp": stamp,
                "payload": json.loads(payload),
            }
            for seq, task, kind, stamp, payload in rows
        ]

    def replay(self) -> dict[str, dict[str, Any]]:
        state: dict[str, dict[str, Any]] = {}
        for event in self.events():
            task = state.setdefault(event["task_id"], {})
            kind, payload = event["kind"], event["payload"]
            if kind == "task.submitted":
                task.update(
                    spec=payload["spec"],
                    idempotency_key=payload["idempotency_key"],
                    trace_context=payload.get("trace_context"),
                    status="pending",
                    attempts=0,
                )
            elif kind == "task.assigned":
                task.update(
                    status="leased",
                    worker_id=payload["worker_id"],
                    lease_until=payload["lease_until"],
                    attempts=payload["attempt"],
                )
            elif kind == "worker.heartbeat":
                if task.get("status") == "leased" and task.get("worker_id") == payload["worker_id"]:
                    task["lease_until"] = payload["lease_until"]
            elif kind == "lease.expired":
                task.update(status="pending", worker_id=None, lease_until=None)
            elif kind == "task.cancelled":
                task.update(status="cancelled", worker_id=None, lease_until=None)
            elif kind == "task.result_committed":
                task.update(
                    status="completed",
                    result=payload["result"],
                    committed_worker_id=payload["worker_id"],
                    worker_id=None,
                    lease_until=None,
                )
            elif kind == "task.failed":
                task.update(
                    status="failed", error=payload["error"], worker_id=None, lease_until=None
                )
        return state

    def submit(self, task_id: str, spec: dict[str, Any], idempotency_key: str | None = None,
               trace_context: dict[str, str] | None = None) -> str:
        key = (
            idempotency_key
            or hashlib.sha256(
                json.dumps([task_id, spec], sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        )
        current = self.state.get(task_id)
        if current:
            if current["idempotency_key"] != key or current["spec"] != spec:
                raise ValueError(f"task {task_id} already exists with different contents")
            return key
        payload: dict[str, Any] = {"spec": spec, "idempotency_key": key}
        if trace_context is not None:
            if not trace_context.get("trace_id") or not trace_context.get("span_id"):
                raise ValueError("trace_context requires trace_id and span_id")
            payload["trace_context"] = dict(trace_context)
        self._append(task_id, "task.submitted", payload)
        self.state = self.replay()
        return key

    def assign(self, worker_id: str, now: float | None = None) -> dict[str, Any] | None:
        now = time.time() if now is None else now
        self.state = self.replay()
        for task_id, task in self.state.items():
            if task["status"] == "leased" and task["lease_until"] <= now:
                self._append(
                    task_id,
                    "lease.expired",
                    {"worker_id": task["worker_id"], "attempt": task["attempts"]},
                )
                task.update(status="pending", worker_id=None, lease_until=None)
        for task_id, task in self.state.items():
            if task["status"] != "pending":
                continue
            attempt = task["attempts"] + 1
            if attempt > self.max_attempts:
                self._append(task_id, "task.failed", {"error": "retry limit exceeded"})
                task.update(status="failed", error="retry limit exceeded")
                continue
            lease_until = now + self.lease_seconds
            self._append(
                task_id,
                "task.assigned",
                {"worker_id": worker_id, "lease_until": lease_until, "attempt": attempt},
            )
            task.update(
                status="leased", worker_id=worker_id, lease_until=lease_until, attempts=attempt
            )
            return {
                "task_id": task_id,
                "idempotency_key": task["idempotency_key"],
                "spec": task["spec"],
                "attempt": attempt,
                "lease_until": lease_until,
                "trace_context": task.get("trace_context"),
            }
        return None

    def heartbeat(self, task_id: str, worker_id: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        self.state = self.replay()
        task = self.state.get(task_id)
        if (
            not task
            or task["status"] != "leased"
            or task["worker_id"] != worker_id
            or task["lease_until"] <= now
        ):
            return False
        lease_until = now + self.lease_seconds
        self._append(
            task_id, "worker.heartbeat", {"worker_id": worker_id, "lease_until": lease_until}
        )
        self.state = self.replay()
        return True

    def commit(
        self, task_id: str, key: str, worker_id: str, result: Any, now: float | None = None
    ) -> bool:
        now = time.time() if now is None else now
        encoded = json.dumps(result, sort_keys=True, separators=(",", ":"))
        self.state = self.replay()
        task = self.state.get(task_id)
        if not task or task["idempotency_key"] != key:
            return False
        if task["status"] == "completed":
            return task.get("committed_worker_id") == worker_id and task["result"] == result
        if (
            task["status"] != "leased"
            or task["worker_id"] != worker_id
            or task["lease_until"] <= now
        ):
            return False
        with self._connect() as db:
            existing = db.execute(
                "SELECT result FROM results WHERE idempotency_key=?", (key,)
            ).fetchone()
            if existing:
                return existing[0] == encoded
            db.execute("INSERT INTO results VALUES (?, ?, ?)", (key, task_id, encoded))
            db.execute(
                "INSERT INTO events(task_id, kind, timestamp, payload) VALUES (?, ?, ?, ?)",
                (
                    task_id,
                    "task.result_committed",
                    now,
                    json.dumps(
                        {"result": result, "idempotency_key": key, "worker_id": worker_id},
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                ),
            )
        self.state = self.replay()
        return True

    def cancel(self, task_id: str) -> bool:
        self.state = self.replay()
        task = self.state.get(task_id)
        if not task or task["status"] in {"completed", "failed", "cancelled"}:
            return False
        self._append(task_id, "task.cancelled", {"worker_id": task.get("worker_id")})
        self.state = self.replay()
        return True

    def result_count(self, key: str) -> int:
        with self._connect() as db:
            return db.execute(
                "SELECT count(*) FROM results WHERE idempotency_key=?", (key,)
            ).fetchone()[0]
