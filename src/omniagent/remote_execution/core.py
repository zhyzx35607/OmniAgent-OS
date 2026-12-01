"""Transactional lease coordinator and idempotent result reconciliation."""

from __future__ import annotations

import fcntl
import json
import os
import time
from pathlib import Path
from threading import RLock
from typing import Any

from .model import ResultEnvelope, TaskEnvelope


class WorkerLease:
    def __init__(self, task: TaskEnvelope, worker_id: str, expires_at: float):
        self.task, self.worker_id, self.expires_at = task, worker_id, expires_at


class EventLog:
    """Append-only event log with process-safe transaction boundaries."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self.replay()

    def transact(self, operation):
        with self._lock, self.path.open("a+", encoding="utf-8") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                state, events = _replay(stream)
                new_events, result = operation(state)
                for kind, data in new_events:
                    event = {"sequence": state["sequence"] + 1, "kind": kind, "data": data}
                    _apply(state, event)
                    events.append(json.dumps(event, sort_keys=True, separators=(",", ":")))
                if new_events:
                    stream.seek(0, os.SEEK_END)
                    stream.write("\n".join(events[-len(new_events):]) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                return result
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    def replay(self) -> dict[str, Any]:
        with self._lock, self.path.open("a+", encoding="utf-8") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
            try:
                return _replay(stream)[0]
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _empty() -> dict[str, Any]:
    return {"sequence": 0, "tasks": {}, "leases": {}, "workers": {}, "completed": {}}


def _replay(stream):
    state, events = _empty(), []
    stream.seek(0)
    for line_number, line in enumerate(stream, 1):
        try:
            event = json.loads(line)
            if event["sequence"] != state["sequence"] + 1:
                raise ValueError("non-contiguous event sequence")
            _apply(state, event)
            events.append(json.dumps(event, sort_keys=True, separators=(",", ":")))
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError(f"invalid remote execution event on line {line_number}") from error
    return state, events


def _apply(state: dict[str, Any], event: dict[str, Any]) -> None:
    data, kind = event["data"], event["kind"]
    task_id = data.get("task_id")
    if kind == "task.submitted":
        if task_id in state["tasks"]:
            raise ValueError("duplicate task submission")
        task = TaskEnvelope(**data["task"])
        state["tasks"][task_id] = {"task": task.__dict__, "status": "pending", "attempt": 0}
    elif kind == "lease.assigned":
        record = state["tasks"][task_id]
        if record["status"] != "pending" or data["attempt"] != record["attempt"] + 1:
            raise ValueError("invalid lease assignment")
        record.update(status="leased", attempt=data["attempt"])
        state["leases"][task_id] = data
        state["workers"][data["worker_id"]] = data["heartbeat_at"]
    elif kind == "lease.heartbeat":
        lease = state["leases"].get(task_id)
        if lease is None or lease["attempt"] != data["attempt"]:
            raise ValueError("heartbeat without active lease")
        lease["expires_at"] = data["expires_at"]
        lease["heartbeat_at"] = data["heartbeat_at"]
        state["workers"][data["worker_id"]] = data["heartbeat_at"]
    elif kind == "lease.expired":
        state["leases"].pop(task_id, None)
        state["tasks"][task_id]["status"] = "pending"
    elif kind == "result.accepted":
        record = state["tasks"][task_id]
        result = ResultEnvelope(**data["result"])
        if result.task_id != task_id or result.run_id != record["task"]["run_id"]:
            raise ValueError("result identity does not match task")
        record["status"] = "completed"
        state["leases"].pop(task_id, None)
        state["completed"][task_id] = data["result"]
    else:
        raise ValueError("unknown event kind")
    state["sequence"] = event["sequence"]


class Coordinator:
    def __init__(self, log: EventLog, *, lease_seconds: float = 15.0, clock=time.time):
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        self.log, self.lease_seconds, self.clock = log, lease_seconds, clock

    @property
    def state(self):
        return self.log.replay()

    def submit(self, task: TaskEnvelope) -> None:
        data = {"task_id": task.task_id, "task": task.__dict__}
        self.log.transact(lambda state: ([ ("task.submitted", data) ], None))

    def dispatch(
        self, worker_id: str, capabilities: set[str] | frozenset[str] = frozenset()
    ) -> WorkerLease | None:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty")
        now = self.clock()
        def assign(state):
            events = []
            for task_id, lease in sorted(state["leases"].items()):
                if lease["expires_at"] <= now:
                    events.append(("lease.expired", {"task_id": task_id, "at": now}))
            expired_ids = {data["task_id"] for kind, data in events if kind == "lease.expired"}
            for task_id, record in sorted(state["tasks"].items()):
                if record["status"] != "pending" and task_id not in expired_ids:
                    continue
                if not set(record["task"]["required_capabilities"]).issubset(capabilities):
                    continue
                attempt = record["attempt"] + 1
                task = TaskEnvelope(**{**record["task"], "attempt": attempt})
                lease = {"task_id": task_id, "worker_id": worker_id, "attempt": attempt,
                         "heartbeat_at": now, "expires_at": now + self.lease_seconds}
                events.append(("lease.assigned", lease))
                return events, WorkerLease(task, worker_id, lease["expires_at"])
            return events, None
        return self.log.transact(assign)

    def heartbeat(self, task_id: str, worker_id: str, attempt: int) -> bool:
        now = self.clock()
        def renew(state):
            lease = state["leases"].get(task_id)
            if (
                lease is None
                or lease["worker_id"] != worker_id
                or lease["attempt"] != attempt
                or lease["expires_at"] <= now
            ):
                return [], False
            data = {
                "task_id": task_id,
                "worker_id": worker_id,
                "attempt": attempt,
                "heartbeat_at": now,
                "expires_at": now + self.lease_seconds,
            }
            return [("lease.heartbeat", data)], True
        return self.log.transact(renew)

    def reconcile(self, result: ResultEnvelope) -> str:
        now = self.clock()
        def commit(state):
            record = state["tasks"].get(result.task_id)
            if record is None or record["task"]["run_id"] != result.run_id:
                return [], "stale"
            prior = state["completed"].get(result.task_id)
            encoded = result.__dict__
            if prior is not None:
                previous = ResultEnvelope(**prior)
                same_delivery = (
                    previous.run_id == result.run_id
                    and previous.attempt == result.attempt
                    and previous.worker_id == result.worker_id
                    and previous.result == result.result
                )
                return [], "duplicate" if same_delivery else "conflict"
            lease = state["leases"].get(result.task_id)
            if (
                lease is None
                or lease["worker_id"] != result.worker_id
                or lease["attempt"] != result.attempt
                or lease["expires_at"] <= now
            ):
                return [], "stale"
            return [("result.accepted", {"task_id": result.task_id, "result": encoded})], "accepted"
        return self.log.transact(commit)
