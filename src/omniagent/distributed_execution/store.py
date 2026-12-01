"""Append-only JSONL transition log with deterministic state replay."""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import RLock
from typing import Any


class EventLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.state = self.replay()

    def replay(self) -> dict[str, Any]:
        state: dict[str, Any] = {"tasks": {}, "workers": {}, "leases": {}, "completions": {},
                                 "fences": {}, "sequence": 0}
        if not self.path.exists():
            return state
        with self.path.open(encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, 1):
                try:
                    event = json.loads(line)
                    if event["sequence"] != state["sequence"] + 1:
                        raise ValueError("non-contiguous sequence")
                    _apply(state, event)
                except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                    raise ValueError(f"invalid scheduler event at line {line_number}") from exc
        return state

    def append(self, kind: str, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            # Refresh under lock to support independent scheduler instances sharing a log.
            self.state = self.replay()
            event = {"sequence": self.state["sequence"] + 1, "kind": kind, "data": data}
            line = json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line)
                stream.flush()
                os.fsync(stream.fileno())
            _apply(self.state, event)
            return event


def _apply(state: dict[str, Any], event: dict[str, Any]) -> None:
    kind, data = event["kind"], event["data"]
    if not isinstance(data, dict):
        raise ValueError("event data must be an object")
    if kind == "task.submitted":
        if data["task_id"] in state["tasks"]:
            raise ValueError("duplicate task submission")
        state["tasks"][data["task_id"]] = {**data, "status": "pending", "attempts": 0}
    elif kind == "worker.seen":
        state["workers"][data["worker_id"]] = data["last_seen"]
    elif kind == "lease.assigned":
        state["leases"][data["task_id"]] = data
        state["fences"][data["task_id"]] = data["fence"]
        task = state["tasks"][data["task_id"]]
        task["status"], task["attempts"] = "leased", task["attempts"] + 1
    elif kind == "lease.renewed":
        state["leases"][data["task_id"]] = data
    elif kind == "lease.expired":
        state["leases"].pop(data["task_id"], None)
        state["tasks"][data["task_id"]]["status"] = "pending"
    elif kind == "task.completed":
        state["leases"].pop(data["task_id"], None)
        state["tasks"][data["task_id"]]["status"] = "completed"
        state["completions"][data["task_id"]] = data
    else:
        raise ValueError("unknown scheduler event")
    state["sequence"] = event["sequence"]
