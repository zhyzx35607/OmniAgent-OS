"""Durable lease coordinator reconstructed from an append-only SQLite log."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..deadline_runtime import DeadlineContext
from .protocol import bounded_remaining_timeout_seconds


@dataclass(frozen=True)
class Worker:
    worker_id: str
    capabilities: frozenset[str]
    metadata: dict[str, Any]


@dataclass(frozen=True)
class TaskClaim:
    task_id: str
    worker_id: str
    fence: int
    attempt: int
    expires_at: float
    schema_version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Lease:
    task_id: str
    worker_id: str
    fence: int
    expires_at: float
    schema_version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Coordinator:
    def __init__(
        self,
        store: str | Path,
        *,
        lease_seconds: float = 5.0,
        max_attempts: int = 3,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ):
        if lease_seconds <= 0 or max_attempts < 1:
            raise ValueError("lease_seconds and max_attempts must be positive")
        self.store = Path(store)
        self.store.parent.mkdir(parents=True, exist_ok=True)
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self.monotonic_clock = monotonic_clock
        self._deadline_contexts: dict[str, DeadlineContext] = {}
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

    def _append(
        self, task_id: str, kind: str, payload: dict[str, Any], timestamp: float | None = None
    ) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO events(task_id, kind, timestamp, payload) VALUES (?, ?, ?, ?)",
                (
                    task_id,
                    kind,
                    time.time() if timestamp is None else timestamp,
                    json.dumps({"version": 1, **payload}, sort_keys=True, separators=(",", ":")),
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
            if payload.get("version") != 1:
                raise ValueError(f"unsupported event version for {kind}")
            if kind == "task.submitted":
                task.update(
                    spec=payload["spec"],
                    idempotency_key=payload["idempotency_key"],
                    trace_context=payload.get("trace_context"),
                    depends_on=payload.get("depends_on", []),
                    capability=payload.get("capability"),
                    budget=payload.get("budget", {}),
                    handoff=payload.get("handoff"),
                    remaining_timeout_seconds=payload.get("remaining_timeout_seconds"),
                    status="pending",
                    attempts=0,
                )
            elif kind == "task.assigned":
                fence = payload.get("fence")
                attempt = payload.get("attempt")
                claim, lease = payload.get("task_claim"), payload.get("lease")
                if (
                    task.get("status") != "pending"
                    or not isinstance(fence, int)
                    or fence <= task.get("fence", 0)
                    or attempt != task.get("attempts", 0) + 1
                    or event["timestamp"] >= payload["lease_until"]
                    or not isinstance(claim, dict)
                    or not isinstance(lease, dict)
                    or claim.get("schema_version") != 1
                    or lease.get("schema_version") != 1
                    or claim.get("fence") != fence
                    or lease.get("fence") != fence
                    or claim.get("worker_id") != payload["worker_id"]
                    or lease.get("worker_id") != payload["worker_id"]
                    or claim.get("task_id") != event["task_id"]
                    or lease.get("task_id") != event["task_id"]
                    or claim.get("expires_at") != payload["lease_until"]
                    or lease.get("expires_at") != payload["lease_until"]
                ):
                    raise ValueError("invalid task claim event")
                task.update(
                    status="leased",
                    worker_id=payload["worker_id"],
                    lease_until=payload["lease_until"],
                    attempts=payload["attempt"],
                    fence=fence,
                )
            elif kind == "worker.heartbeat":
                if (
                    task.get("status") == "leased"
                    and task.get("worker_id") == payload["worker_id"]
                    and task.get("fence") == payload.get("fence")
                    and event["timestamp"] < task["lease_until"]
                    and payload["lease_until"] > task["lease_until"]
                ):
                    task["lease_until"] = payload["lease_until"]
                else:
                    raise ValueError("invalid lease renewal event")
            elif kind == "lease.expired":
                if (
                    task.get("status") != "leased"
                    or task.get("fence") != payload.get("fence")
                    or event["timestamp"] < task["lease_until"]
                ):
                    raise ValueError("invalid lease expiry event")
                task.update(status="pending", worker_id=None, lease_until=None)
            elif kind == "task.cancelled":
                task.update(status="cancelled", worker_id=None, lease_until=None)
            elif kind == "task.result_committed":
                if (
                    task.get("status") != "leased"
                    or task.get("worker_id") != payload.get("worker_id")
                    or task.get("fence") != payload.get("fence")
                    or task.get("idempotency_key") != payload.get("idempotency_key")
                    or event["timestamp"] >= task["lease_until"]
                ):
                    raise ValueError("invalid result commit event")
                task.update(
                    status="completed",
                    result=payload["result"],
                    committed_worker_id=payload["worker_id"],
                    worker_id=None,
                    lease_until=None,
                )
            elif kind == "task.failed":
                task.update(
                    status="failed",
                    error=payload["error"],
                    error_class=payload.get("error_class"),
                    worker_id=None,
                    lease_until=None,
                )
        return state

    def submit(
        self,
        task_id: str,
        spec: dict[str, Any],
        idempotency_key: str | None = None,
        trace_context: dict[str, str] | None = None,
        *,
        depends_on: tuple[str, ...] = (),
        capability: str | None = None,
        budget: dict[str, Any] | None = None,
        handoff: dict[str, Any] | None = None,
        remaining_timeout_seconds: float | None = None,
    ) -> str:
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
        payload: dict[str, Any] = {
            "spec": spec,
            "idempotency_key": key,
            "depends_on": list(depends_on),
            "capability": capability,
            "budget": budget or {},
            "handoff": handoff,
        }
        if remaining_timeout_seconds is not None:
            payload["remaining_timeout_seconds"] = bounded_remaining_timeout_seconds(
                remaining_timeout_seconds
            )
            self._deadline_contexts[task_id] = DeadlineContext.after(
                payload["remaining_timeout_seconds"], clock=self.monotonic_clock
            )
        if trace_context is not None:
            if not trace_context.get("trace_id") or not trace_context.get("span_id"):
                raise ValueError("trace_context requires trace_id and span_id")
            payload["trace_context"] = dict(trace_context)
        self._append(task_id, "task.submitted", payload)
        self.state = self.replay()
        return key

    def assign(
        self, worker_id: str, now: float | None = None, *, transport_overhead_seconds: float = 0
    ) -> dict[str, Any] | None:
        now = time.time() if now is None else now
        self.state = self.replay()
        return self.claim(worker_id, now=now, transport_overhead_seconds=transport_overhead_seconds)

    def register_worker(
        self,
        worker_id: str,
        capabilities: set[str] | frozenset[str],
        metadata: dict[str, Any] | None = None,
    ) -> Worker:
        if not worker_id or any(not item for item in capabilities):
            raise ValueError("worker id and capabilities must be non-empty")
        worker = Worker(worker_id, frozenset(capabilities), dict(metadata or {}))
        self._append(
            "_workers",
            "worker.registered",
            {
                "worker_id": worker.worker_id,
                "capabilities": sorted(worker.capabilities),
                "metadata": worker.metadata,
            },
        )
        return worker

    def workers(self) -> dict[str, Worker]:
        result = {}
        for event in self.events():
            if event["kind"] == "worker.registered":
                payload = event["payload"]
                result[payload["worker_id"]] = Worker(
                    payload["worker_id"], frozenset(payload["capabilities"]), payload["metadata"]
                )
        return result

    def claim(
        self, worker_id: str, now: float | None = None, *, transport_overhead_seconds: float = 0
    ) -> dict[str, Any] | None:
        now = time.time() if now is None else now
        self.state = self.replay()
        worker = self.workers().get(worker_id)
        for task_id, task in self.state.items():
            if "status" not in task:
                continue
            if task.get("status") == "leased" and task["lease_until"] <= now:
                self._append(
                    task_id,
                    "lease.expired",
                    {
                        "worker_id": task["worker_id"],
                        "attempt": task["attempts"],
                        "fence": task["fence"],
                    },
                    now,
                )
                task.update(status="pending", worker_id=None, lease_until=None)
        for task_id, task in self.state.items():
            if task.get("status") != "pending":
                continue
            remaining_timeout = task.get("remaining_timeout_seconds")
            if remaining_timeout is not None:
                deadline = self._deadline_contexts.get(task_id)
                if deadline is None:
                    error = "deadline context unavailable after recovery"
                    self._append(
                        task_id,
                        "task.failed",
                        {"error": error, "error_class": "deadline_exceeded"},
                        now,
                    )
                    task.update(status="failed", error=error, error_class="deadline_exceeded")
                    continue
                remaining_timeout = bounded_remaining_timeout_seconds(
                    deadline.remaining_seconds(), overhead_seconds=transport_overhead_seconds
                )
                if remaining_timeout <= 0:
                    error = "deadline exceeded before dispatch"
                    self._append(
                        task_id,
                        "task.failed",
                        {"error": error, "error_class": "deadline_exceeded"},
                        now,
                    )
                    task.update(status="failed", error=error, error_class="deadline_exceeded")
                    continue
            attempt = task["attempts"] + 1
            if attempt > self.max_attempts:
                self._append(task_id, "task.failed", {"error": "retry limit exceeded"})
                task.update(status="failed", error="retry limit exceeded")
                continue
            if task.get("capability") and (
                not worker or task["capability"] not in worker.capabilities
            ):
                continue
            if any(
                self.state.get(dep, {}).get("status") != "completed"
                for dep in task.get("depends_on", [])
            ):
                continue
            lease_until = now + self.lease_seconds
            fence = task.get("fence", 0) + 1
            claim = TaskClaim(task_id, worker_id, fence, attempt, lease_until)
            lease = Lease(task_id, worker_id, fence, lease_until)
            self._append(
                task_id,
                "task.assigned",
                {
                    "worker_id": worker_id,
                    "lease_until": lease_until,
                    "attempt": attempt,
                    "fence": fence,
                    "task_claim": claim.to_dict(),
                    "lease": lease.to_dict(),
                },
                now,
            )
            task.update(
                status="leased",
                worker_id=worker_id,
                lease_until=lease_until,
                attempts=attempt,
                fence=fence,
            )
            return {
                "task_id": task_id,
                "idempotency_key": task["idempotency_key"],
                "spec": task["spec"],
                "attempt": attempt,
                "fence": fence,
                "lease_until": lease_until,
                "trace_context": task.get("trace_context"),
                "remaining_timeout_seconds": remaining_timeout,
            }
        return None

    def heartbeat(
        self, task_id: str, worker_id: str, now: float | None = None, fence: int | None = None
    ) -> bool:
        now = time.time() if now is None else now
        self.state = self.replay()
        task = self.state.get(task_id)
        if (
            not task
            or task["status"] != "leased"
            or task["worker_id"] != worker_id
            or (fence is not None and task.get("fence") != fence)
            or task["lease_until"] <= now
        ):
            return False
        lease_until = now + self.lease_seconds
        self._append(
            task_id,
            "worker.heartbeat",
            {"worker_id": worker_id, "fence": task["fence"], "lease_until": lease_until},
            now,
        )
        self.state = self.replay()
        return True

    def commit(
        self,
        task_id: str,
        key: str,
        worker_id: str,
        result: Any,
        now: float | None = None,
        fence: int | None = None,
    ) -> bool:
        now = time.time() if now is None else now
        encoded = json.dumps(result, sort_keys=True, separators=(",", ":"))
        self.state = self.replay()
        task = self.state.get(task_id)
        if not task or task["idempotency_key"] != key:
            return False
        if task["status"] == "completed":
            if (
                task.get("committed_worker_id") == worker_id
                and task["result"] == result
                and (fence is None or fence == task.get("fence"))
            ):
                return True
            return False
        deadline = self._deadline_contexts.get(task_id)
        if task.get("remaining_timeout_seconds") is not None and (
            deadline is None or deadline.expired
        ):
            error = "deadline exceeded before result commit"
            self._append(
                task_id,
                "task.failed",
                {"error": error, "error_class": "deadline_exceeded"},
                now,
            )
            self.state = self.replay()
            return False
        if (
            task["status"] != "leased"
            or task["worker_id"] != worker_id
            or (fence is not None and task.get("fence") != fence)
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
                        {
                            "version": 1,
                            "result": result,
                            "idempotency_key": key,
                            "worker_id": worker_id,
                            "fence": task["fence"],
                        },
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
