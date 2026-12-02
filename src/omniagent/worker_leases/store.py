"""Durable JSONL event store with process-safe atomic transitions."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
from pathlib import Path
from threading import RLock
from typing import Any, Protocol, TypeVar

T = TypeVar("T")
State = dict[str, Any]


class LeaseStore(Protocol):
    def transact(self, operation: Any) -> Any: ...

    def replay(self) -> State: ...


class SQLiteLeaseStore:
    """Transactional SQLite event store, safe for concurrent coordinators."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS lease_events "
                "(sequence INTEGER PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def replay(self) -> State:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT sequence, kind, data FROM lease_events ORDER BY sequence"
            ).fetchall()
        state = _empty_state()
        for sequence, kind, encoded in rows:
            event = {"sequence": sequence, "kind": kind, "data": json.loads(encoded)}
            if sequence != state["sequence"] + 1:
                raise ValueError("non-contiguous lease event sequence")
            _apply(state, event)
        return state

    def transact(self, operation: Any) -> T:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                rows = connection.execute(
                    "SELECT sequence, kind, data FROM lease_events ORDER BY sequence"
                ).fetchall()
                state = _empty_state()
                for sequence, kind, encoded in rows:
                    event = {"sequence": sequence, "kind": kind, "data": json.loads(encoded)}
                    if sequence != state["sequence"] + 1:
                        raise ValueError("non-contiguous lease event sequence")
                    _apply(state, event)
                events, result = operation(state)
                sequence = state["sequence"]
                for kind, data in events:
                    sequence += 1
                    event = {"sequence": sequence, "kind": kind, "data": data}
                    _apply(state, event)
                    connection.execute(
                        "INSERT INTO lease_events(sequence, kind, data) VALUES (?, ?, ?)",
                        (
                            sequence,
                            kind,
                            json.dumps(
                                data,
                                sort_keys=True,
                                separators=(",", ":"),
                                allow_nan=False,
                            ),
                        ),
                    )
                connection.commit()
                return result
            except BaseException:
                connection.rollback()
                raise


class EventLog:
    """Append-only log; each transaction locks across replay, decision, and fsync."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.state = self.replay()

    def replay(self) -> State:
        state = _empty_state()
        if not self.path.exists():
            return state
        with self.path.open(encoding="utf-8") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
            try:
                return _replay_stream(stream)
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    def events(self) -> list[dict[str, Any]]:
        """Return the validated append-only history in sequence order."""
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
            try:
                return _replay_stream(stream)["events"]
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    def transact(self, operation: Any) -> T:
        """Run operation against current state and durably append its event batch."""
        with self._lock, self.path.open("a+", encoding="utf-8") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                stream.seek(0)
                state = _replay_stream(stream)
                events, result = operation(state)
                encoded: list[str] = []
                for kind, data in events:
                    event = {"sequence": state["sequence"] + 1, "kind": kind, "data": data}
                    _apply(state, event)
                    encoded.append(
                        json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)
                        + "\n"
                    )
                if encoded:
                    stream.seek(0, os.SEEK_END)
                    stream.writelines(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
                self.state = state
                return result
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _empty_state() -> State:
    return {
        "tasks": {},
        "workers": {},
        "leases": {},
        "completions": {},
        "fences": {},
        "requests": {},
        "events": [],
        "sequence": 0,
    }


def _replay_stream(stream: Any) -> State:
    state = _empty_state()
    stream.seek(0)
    for line_number, line in enumerate(stream, 1):
        try:
            event = json.loads(line)
            if event["sequence"] != state["sequence"] + 1:
                raise ValueError("non-contiguous sequence")
            _apply(state, event)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid worker lease event at line {line_number}") from exc
    return state


def _apply(state: State, event: dict[str, Any]) -> None:
    kind, data = event["kind"], event["data"]
    if not isinstance(data, dict):
        raise ValueError("event data must be an object")
    if kind == "task.submitted":
        if data["task_id"] in state["tasks"]:
            raise ValueError("duplicate task submission")
        task = dict(data)
        task.setdefault("run_id", "default")
        state["tasks"][data["task_id"]] = {**task, "status": "pending", "attempts": 0}
    elif kind == "worker.seen":
        state["workers"][data["worker_id"]] = data["last_seen"]
    elif kind == "request.bound":
        prior = state["requests"].get(data["request_id"])
        if prior is not None:
            raise ValueError("duplicate acquisition request id")
        lease = state["leases"].get(data["task_id"])
        if (
            lease is None
            or lease["fence"] != data["fence"]
            or lease["worker_id"] != data["worker_id"]
        ):
            raise ValueError("request binding does not match active lease")
        state["requests"][data["request_id"]] = data
    elif kind == "lease.assigned":
        task_id = data["task_id"]
        data.setdefault("run_id", state["tasks"].get(task_id, {}).get("run_id", "default"))
        previous = state["fences"].get(task_id, 0)
        if (
            data["fence"] != previous + 1
            or task_id not in state["tasks"]
            or task_id in state["leases"]
            or state["tasks"][task_id]["status"] != "pending"
            or data["run_id"] != state["tasks"][task_id]["run_id"]
        ):
            raise ValueError("non-monotonic or unknown lease assignment")
        state["leases"][task_id] = data
        state["fences"][task_id] = data["fence"]
        task = state["tasks"][task_id]
        task["status"], task["attempts"] = "leased", task["attempts"] + 1
    elif kind == "lease.renewed":
        current = state["leases"].get(data["task_id"])
        data.setdefault("run_id", current.get("run_id", "default") if current else "default")
        if (
            current is None
            or current["worker_id"] != data["worker_id"]
            or current["fence"] != data["fence"]
            or data["expires_at"] < current["expires_at"]
            or data["run_id"] != current.get("run_id", "default")
        ):
            raise ValueError("renewal does not match current lease")
        state["leases"][data["task_id"]] = data
    elif kind in {"lease.expired", "lease.released", "lease.revoked"}:
        lease = state["leases"].get(data["task_id"])
        if lease is None:
            raise ValueError("cannot end a missing lease")
        if "fence" in data and (
            lease["worker_id"] != data["worker_id"] or lease["fence"] != data["fence"]
        ):
            raise ValueError("lease-ending event has a stale token")
        if kind == "lease.expired" and data.get("at", lease["expires_at"]) < lease["expires_at"]:
            raise ValueError("lease expired before its deadline")
        if kind in {"lease.released", "lease.revoked"} and (
            lease["worker_id"] != data["worker_id"] or lease["fence"] != data["fence"]
        ):
            raise ValueError("release does not match current lease")
        state["leases"].pop(data["task_id"], None)
        if state["tasks"][data["task_id"]]["status"] != "completed":
            state["tasks"][data["task_id"]]["status"] = "pending"
    elif kind == "task.completed":
        lease = state["leases"].get(data["task_id"])
        data.setdefault("run_id", lease.get("run_id", "default") if lease else "default")
        if (
            lease is None
            or lease["worker_id"] != data["worker_id"]
            or lease["fence"] != data["fence"]
            or data["completed_at"] >= lease["expires_at"]
            or data["run_id"] != lease.get("run_id", "default")
        ):
            raise ValueError("completion does not match an active current lease")
        state["leases"].pop(data["task_id"], None)
        state["tasks"][data["task_id"]]["status"] = "completed"
        state["completions"][data["task_id"]] = data
    else:
        raise ValueError("unknown worker lease event")
    state["sequence"] = event["sequence"]
    state["events"].append(event)
