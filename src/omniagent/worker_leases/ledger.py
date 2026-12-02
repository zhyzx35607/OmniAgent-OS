"""Atomic lease state transitions, append-only event log, and SQLite persistence."""

from __future__ import annotations

import fcntl
import json
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .model import Lease, json_value, valid_id


class EventLog:
    """Append-only JSONL log; replay validates every transition deterministically."""

    _mutation_lock = threading.RLock()

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)

    def append(self, kind: str, data: dict[str, Any]) -> None:
        with self._lock, self.path.open("a+", encoding="utf-8") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            stream.seek(0)
            sequence = sum(1 for _ in stream) + 1
            stream.seek(0, 2)
            stream.write(
                json.dumps(
                    {"sequence": sequence, "kind": kind, "data": data},
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                + "\n"
            )
            stream.flush()
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    def events(self) -> list[dict[str, Any]]:
        with self._lock, self.path.open(encoding="utf-8") as stream:
            events = []
            for line_number, line in enumerate(stream, 1):
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as error:
                    raise ValueError(f"invalid worker lease event at line {line_number}") from error
                if event.get("sequence") != line_number or not isinstance(event.get("data"), dict):
                    raise ValueError(f"invalid worker lease event at line {line_number}")
                events.append(event)
            return events

    def replay(self) -> dict[str, Any]:
        state: dict[str, Any] = {"tasks": {}, "completions": {}, "events": []}
        for event in self.events():
            _apply(state, event)
        return state


def _apply(state: dict[str, Any], event: dict[str, Any]) -> None:
    kind, data = event.get("kind"), event.get("data", {})
    task_id = data.get("task_id")
    task = state["tasks"].get(task_id)
    try:
        if kind == "task.submitted":
            if task_id in state["tasks"]:
                raise ValueError("duplicate task")
            state["tasks"][task_id] = {
                "payload": data["payload"],
                "status": "pending",
                "fence": 0,
                "owner": None,
                "expires_at": None,
            }
        elif task is None:
            raise ValueError("unknown task")
        elif kind == "lease.assigned":
            if task["status"] == "completed" or data["fence"] != task["fence"] + 1:
                raise ValueError("invalid assignment")
            if task["owner"] is not None and task["expires_at"] > data["at"]:
                raise ValueError("active lease")
            task.update(
                status="leased",
                fence=data["fence"],
                owner=data["worker_id"],
                expires_at=data["expires_at"],
                acquired_at=data["at"],
            )
        elif kind == "lease.renewed":
            if (
                task["status"] != "leased"
                or task["fence"] != data["fence"]
                or task["owner"] != data["worker_id"]
                or task["expires_at"] <= data["at"]
                or data["expires_at"] <= task["expires_at"]
            ):
                raise ValueError("invalid renewal")
            task["expires_at"] = data["expires_at"]
        elif kind in ("lease.expired", "lease.revoked"):
            if (
                task["status"] != "leased"
                or task["fence"] != data["fence"]
                or task["owner"] != data["worker_id"]
            ):
                raise ValueError("invalid lease release")
            if kind == "lease.expired" and task["expires_at"] > data["at"]:
                raise ValueError("lease has not expired")
            task.update(status="pending", owner=None, expires_at=None)
        elif kind == "task.completed":
            if (
                task["status"] != "leased"
                or task["fence"] != data["fence"]
                or task["owner"] != data["worker_id"]
                or task["expires_at"] <= data["completed_at"]
            ):
                raise ValueError("invalid completion")
            task.update(status="completed", owner=data["worker_id"], expires_at=None)
            state["completions"][task_id] = {
                "worker_id": data["worker_id"],
                "fence": data["fence"],
                "result": data["result"],
                "run_id": data.get("run_id"),
            }
        else:
            raise ValueError("unknown event kind")
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"invalid worker lease event: {error}") from error
    state["events"].append(event)


class SQLiteLeaseStore:
    """Transactional store shared by independent schedulers/processes."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        with self.connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks(
                    task_id TEXT PRIMARY KEY, payload TEXT NOT NULL, run_id TEXT,
                    status TEXT NOT NULL, fence INTEGER NOT NULL DEFAULT 0,
                    worker_id TEXT, acquired_at REAL, expires_at REAL, result TEXT
                );
                CREATE TABLE IF NOT EXISTS lease_requests(
                    request_id TEXT PRIMARY KEY, task_id TEXT, fence INTEGER,
                    worker_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events(
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL, data TEXT NOT NULL
                );
                """
            )

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def transaction(self, callback):
        with self._lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                value = callback(db)
                db.commit()
                return value
            except BaseException:
                db.rollback()
                raise

    @staticmethod
    def encode(value: Any) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)

    @staticmethod
    def lease(row: sqlite3.Row | None) -> Lease | None:
        if row is None:
            return None
        return Lease(
            row["task_id"],
            row["worker_id"],
            row["fence"],
            row["acquired_at"],
            row["expires_at"],
            row["run_id"],
        )


class Scheduler:
    def __init__(
        self,
        store: EventLog | SQLiteLeaseStore,
        *,
        lease_seconds: float = 30,
        max_lease_seconds: float | None = None,
        clock: Callable[[], float] = time.time,
    ):
        if lease_seconds <= 0 or (
            max_lease_seconds is not None and max_lease_seconds < lease_seconds
        ):
            raise ValueError("invalid lease duration")
        self.store = store
        self.lease_seconds = float(lease_seconds)
        self.max_lease_seconds = float(max_lease_seconds or lease_seconds)
        self.clock = clock
        self._lock = threading.RLock()
        if isinstance(store, EventLog):
            self._state = store.replay()
        else:
            self._state = None

    @property
    def state(self) -> dict[str, Any]:
        if isinstance(self.store, EventLog):
            return self.store.replay()
        with self.store.connect() as db:
            tasks = {
                row["task_id"]: {
                    "payload": json.loads(row["payload"]),
                    "status": row["status"],
                    "fence": row["fence"],
                    "owner": row["worker_id"],
                    "expires_at": row["expires_at"],
                }
                for row in db.execute("SELECT * FROM tasks")
            }
            completions = {
                row["task_id"]: {
                    "worker_id": row["worker_id"],
                    "fence": row["fence"],
                    "result": json.loads(row["result"]),
                    "run_id": row["run_id"],
                }
                for row in db.execute("SELECT * FROM tasks WHERE status='completed'")
            }
            events = [
                {"sequence": row["sequence"], "kind": row["kind"], "data": json.loads(row["data"])}
                for row in db.execute("SELECT * FROM events ORDER BY sequence")
            ]
            return {"tasks": tasks, "completions": completions, "events": events}

    def _event(self, kind: str, data: dict[str, Any]) -> None:
        if isinstance(self.store, EventLog):
            events = self.store.events()
            event = {"sequence": len(events) + 1, "kind": kind, "data": data}
            state = self.store.replay()
            _apply(state, event)
            self.store.append(kind, data)
            return
        encoded = self.store.encode(data)
        self._db.execute("INSERT INTO events(kind,data) VALUES(?,?)", (kind, encoded))

    def submit(self, task_id: str, payload: dict[str, Any], *, run_id: str | None = None) -> None:
        valid_id(task_id, "task_id")
        payload = json_value(payload)
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object")
        now = float(self.clock())
        data = {"task_id": task_id, "payload": payload, "run_id": run_id, "at": now}
        if isinstance(self.store, EventLog):
            self.store.append("task.submitted", data)
            self.store.replay()
        else:

            def op(db):
                self._db = db
                db.execute(
                    "INSERT INTO tasks(task_id,payload,run_id,status) VALUES(?,?,?,'pending')",
                    (task_id, self.store.encode(payload), run_id),
                )
                self._event("task.submitted", data)

            self.store.transaction(op)

    def _mutate(self, fn):
        if isinstance(self.store, EventLog):
            with EventLog._mutation_lock:
                state = self.store.replay()
                result = fn(state, None)
                return result

        def op(db):
            self._db = db
            return fn(None, db)

        return self.store.transaction(op)

    def _db_emit(self, kind, data):
        self._event(kind, data)

    def acquire(self, worker_id: str, request_id: str | None = None) -> Lease | None:
        return self.poll(worker_id, request_id=request_id)

    def poll(self, worker_id: str, request_id: str | None = None) -> Lease | None:
        valid_id(worker_id, "worker_id")
        if request_id is not None:
            valid_id(request_id, "request_id")
        now = float(self.clock())

        def fn(state, db):
            if db is not None and request_id:
                prior = db.execute(
                    "SELECT * FROM lease_requests WHERE request_id=?", (request_id,)
                ).fetchone()
                if prior:
                    if prior["worker_id"] != worker_id or prior["task_id"] is None:
                        return None
                    row = db.execute(
                        "SELECT * FROM tasks WHERE task_id=? AND fence=? "
                        "AND worker_id=? AND expires_at>?",
                        (prior["task_id"], prior["fence"], worker_id, now),
                    ).fetchone()
                    return self.store.lease(row)
            if state is not None:
                state = self.store.replay()
                for tid, task in state["tasks"].items():
                    if task["status"] == "leased" and task["expires_at"] <= now:
                        self.store.append(
                            "lease.expired",
                            {
                                "task_id": tid,
                                "worker_id": task["owner"],
                                "fence": task["fence"],
                                "at": now,
                            },
                        )
                        state = self.store.replay()
                candidates = sorted(
                    (tid, t) for tid, t in state["tasks"].items() if t["status"] == "pending"
                )
                if not candidates:
                    return None
                tid, task = candidates[0]
                fence = task["fence"] + 1
                expiry = now + self.lease_seconds
                data = {
                    "task_id": tid,
                    "worker_id": worker_id,
                    "fence": fence,
                    "at": now,
                    "expires_at": expiry,
                    "run_id": None,
                }
                self.store.append("lease.assigned", data)
                return Lease(tid, worker_id, fence, now, expiry)
            rows = db.execute(
                "SELECT * FROM tasks WHERE status='leased' AND expires_at<=?", (now,)
            ).fetchall()
            for row in rows:
                data = {
                    "task_id": row["task_id"],
                    "worker_id": row["worker_id"],
                    "fence": row["fence"],
                    "at": now,
                }
                db.execute(
                    "UPDATE tasks SET status='pending',worker_id=NULL,expires_at=NULL "
                    "WHERE task_id=?",
                    (row["task_id"],),
                )
                self._db_emit("lease.expired", data)
            row = db.execute(
                "SELECT * FROM tasks WHERE status='pending' ORDER BY task_id LIMIT 1"
            ).fetchone()
            if row is None:
                if request_id:
                    db.execute(
                        "INSERT INTO lease_requests VALUES(?,NULL,NULL,?)", (request_id, worker_id)
                    )
                return None
            expiry = now + self.lease_seconds
            fence = row["fence"] + 1
            db.execute(
                "UPDATE tasks SET status='leased',fence=?,worker_id=?,acquired_at=?,"
                "expires_at=? WHERE task_id=?",
                (fence, worker_id, now, expiry, row["task_id"]),
            )
            if request_id:
                db.execute(
                    "INSERT INTO lease_requests VALUES(?,?,?,?)",
                    (request_id, row["task_id"], fence, worker_id),
                )
            self._db_emit(
                "lease.assigned",
                {
                    "task_id": row["task_id"],
                    "worker_id": worker_id,
                    "fence": fence,
                    "at": now,
                    "expires_at": expiry,
                    "run_id": row["run_id"],
                },
            )
            return Lease(row["task_id"], worker_id, fence, now, expiry, row["run_id"])

        return self._mutate(fn)

    def renew(
        self, task_id: str, worker_id: str, fence: int, seconds: float | None = None
    ) -> Lease | None:
        now = float(self.clock())
        duration = self.lease_seconds if seconds is None else float(seconds)
        if duration <= 0:
            raise ValueError("renewal duration must be positive")

        def fn(state, db):
            task = (
                state["tasks"].get(task_id)
                if state is not None
                else db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            )
            if task is None:
                return None
            owner = task.get("owner") if state is not None else task["worker_id"]
            status = task.get("status") if state is not None else task["status"]
            current_exp = task.get("expires_at") if state is not None else task["expires_at"]
            old_exp = current_exp
            if state is not None:
                for event in reversed(state["events"]):
                    if (
                        event.get("kind") == "lease.renewed"
                        and event["data"].get("task_id") == task_id
                        and event["data"].get("fence") == fence
                    ):
                        old_exp = event["data"]["expires_at"]
                        break
            old_fence = task.get("fence") if state is not None else task["fence"]
            if (
                status != "leased"
                or owner != worker_id
                or old_fence != fence
                or current_exp <= now
            ):
                return None
            expiry = min(max(now + duration, old_exp + 1e-9), old_exp + self.max_lease_seconds)
            data = {
                "task_id": task_id,
                "worker_id": worker_id,
                "fence": fence,
                "at": now,
                "expires_at": expiry,
            }
            if state is not None:
                self.store.append("lease.renewed", data)
            else:
                db.execute("UPDATE tasks SET expires_at=? WHERE task_id=?", (expiry, task_id))
                self._db_emit("lease.renewed", data)
            return Lease(
                task_id,
                worker_id,
                fence,
                task.get("acquired_at", now) if state is not None else task["acquired_at"],
                expiry,
                task.get("run_id") if state is not None else task["run_id"],
            )

        return self._mutate(fn)

    def reassign(self, task_id: str, worker_id: str) -> Lease | None:
        if isinstance(self.store, EventLog):
            task = self.state["tasks"].get(task_id)
            if not task or task["status"] == "completed":
                return None
            if task["status"] == "leased":
                self.revoke(task_id, task["owner"], task["fence"])
        return self.acquire(worker_id)

    def revoke(self, task_id: str, worker_id: str, fence: int) -> bool:
        now = float(self.clock())

        def fn(state, db):
            task = (
                state["tasks"].get(task_id)
                if state is not None
                else db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            )
            if not task:
                return False
            owner = task.get("owner") if state is not None else task["worker_id"]
            status = task.get("status") if state is not None else task["status"]
            f = task.get("fence") if state is not None else task["fence"]
            if status != "leased" or owner != worker_id or f != fence:
                return False
            data = {"task_id": task_id, "worker_id": worker_id, "fence": fence, "at": now}
            if state is not None:
                self.store.append("lease.revoked", data)
            else:
                db.execute(
                    "UPDATE tasks SET status='pending',worker_id=NULL,expires_at=NULL "
                    "WHERE task_id=?",
                    (task_id,),
                )
                self._db_emit("lease.revoked", data)
            return True

        return self._mutate(fn)

    def complete(self, task_id: str, worker_id: str, fence: int, result: Any) -> bool:
        result = json_value(result)
        now = float(self.clock())

        def fn(state, db):
            if state is not None:
                state = self.store.replay()
                task = state["tasks"].get(task_id)
                if task and task["status"] == "completed":
                    return (
                        state["completions"][task_id]["worker_id"] == worker_id
                        and state["completions"][task_id]["fence"] == fence
                        and state["completions"][task_id]["result"] == result
                    )
                if (
                    not task
                    or task["status"] != "leased"
                    or task["owner"] != worker_id
                    or task["fence"] != fence
                    or task["expires_at"] <= now
                ):
                    return False
                self.store.append(
                    "task.completed",
                    {
                        "task_id": task_id,
                        "worker_id": worker_id,
                        "fence": fence,
                        "result": result,
                        "completed_at": now,
                    },
                )
                return True
            row = db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if not row:
                return False
            if row["status"] == "completed":
                return (
                    row["worker_id"] == worker_id
                    and row["fence"] == fence
                    and json.loads(row["result"]) == result
                )
            if (
                row["status"] != "leased"
                or row["worker_id"] != worker_id
                or row["fence"] != fence
                or row["expires_at"] <= now
            ):
                return False
            db.execute(
                "UPDATE tasks SET status='completed',expires_at=NULL,result=? WHERE task_id=?",
                (self.store.encode(result), task_id),
            )
            self._db_emit(
                "task.completed",
                {
                    "task_id": task_id,
                    "worker_id": worker_id,
                    "fence": fence,
                    "result": result,
                    "completed_at": now,
                },
            )
            return True

        return self._mutate(fn)

    def reconcile(self) -> dict[str, list[str]]:
        now = float(self.clock())
        expired = []
        if isinstance(self.store, EventLog):
            for tid, task in sorted(self.state["tasks"].items()):
                if task["status"] == "leased" and task["expires_at"] <= now:
                    self.store.append(
                        "lease.expired",
                        {
                            "task_id": tid,
                            "worker_id": task["owner"],
                            "fence": task["fence"],
                            "at": now,
                        },
                    )
                    expired.append(tid)
        else:

            def op(db):
                self._db = db
                for row in db.execute(
                    "SELECT * FROM tasks WHERE status='leased' AND expires_at<=? ORDER BY task_id",
                    (now,),
                ).fetchall():
                    db.execute(
                        "UPDATE tasks SET status='pending',worker_id=NULL,expires_at=NULL "
                        "WHERE task_id=?",
                        (row["task_id"],),
                    )
                    self._db_emit(
                        "lease.expired",
                        {
                            "task_id": row["task_id"],
                            "worker_id": row["worker_id"],
                            "fence": row["fence"],
                            "at": now,
                        },
                    )
                    expired.append(row["task_id"])

            self.store.transaction(op)
        state = self.state
        return {
            "expired": expired,
            "pending": sorted(t for t, x in state["tasks"].items() if x["status"] == "pending"),
            "completed": sorted(t for t, x in state["tasks"].items() if x["status"] == "completed"),
            "conflicts": [],
        }
