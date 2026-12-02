"""Deterministic event-DAG reconstruction and timing analysis."""

from __future__ import annotations

import heapq
import json
import math
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Event:
    event_id: str
    run_id: str
    task_id: str
    attempt: int
    worker_id: str
    kind: str
    timestamp: float
    parent_ids: tuple[str, ...] = ()
    payload: Any = None

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> Event:
        event = cls(value["event_id"], value["run_id"], value["task_id"], value["attempt"],
                    value["worker_id"], value["kind"], value["timestamp"],
                    tuple(value.get("parent_ids", ())), value.get("payload"))
        if any(not isinstance(x, str) or not x for x in
               (event.event_id, event.run_id, event.task_id, event.worker_id, event.kind)):
            raise ValueError("identifiers and kind must be non-empty strings")
        if type(event.attempt) is not int or event.attempt < 1:
            raise ValueError("attempt must be a positive integer")
        if (type(event.timestamp) not in (int, float) or not math.isfinite(event.timestamp)
                or event.timestamp < 0):
            raise ValueError("timestamp must be non-negative")
        if not isinstance(event.parent_ids, tuple):
            raise ValueError("parent_ids must be a sequence of identifiers")
        if any(not isinstance(parent, str) or not parent for parent in event.parent_ids):
            raise ValueError("parent_ids must contain non-empty strings")
        return event


@dataclass(frozen=True)
class Diagnostic:
    code: str
    event_id: str
    detail: str


@dataclass(frozen=True)
class Reconstruction:
    ordered_events: tuple[Event, ...]
    diagnostics: tuple[Diagnostic, ...]
    critical_path: tuple[str, ...]
    critical_path_total: float
    blocked_time: dict[str, float]

    def summary(self) -> dict[str, Any]:
        return {"ordered_event_ids": [e.event_id for e in self.ordered_events],
                "diagnostics": [d.__dict__ for d in self.diagnostics],
                "critical_path": list(self.critical_path),
                "critical_path_total": self.critical_path_total,
                "blocked_time": dict(sorted(self.blocked_time.items()))}


def reconstruct(events: list[Event]) -> Reconstruction:
    by_id: dict[str, Event] = {}
    diagnostics: list[Diagnostic] = []
    for event in events:
        if event.event_id in by_id:
            diagnostics.append(Diagnostic("duplicate_event", event.event_id, "event id repeated"))
        else:
            by_id[event.event_id] = event
    children: dict[str, set[str]] = {key: set() for key in by_id}
    indegree = {key: 0 for key in by_id}
    parents: dict[str, set[str]] = {key: set() for key in by_id}
    for event in by_id.values():
        for parent_id in event.parent_ids:
            parent = by_id.get(parent_id)
            if parent is None:
                diagnostics.append(Diagnostic("orphan_event", event.event_id,
                                              f"missing parent {parent_id}"))
            else:
                if parent_id in parents[event.event_id]:
                    continue
                parents[event.event_id].add(parent_id)
                children[parent_id].add(event.event_id)
                indegree[event.event_id] += 1
                if parent.timestamp > event.timestamp:
                    diagnostics.append(Diagnostic("timestamp_inconsistency", event.event_id,
                                                  f"parent {parent_id} occurs later"))
    ready = [(by_id[key].timestamp, key) for key, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    ordered: list[str] = []
    while ready:
        _, current = heapq.heappop(ready)
        ordered.append(current)
        for child in sorted(children[current]):
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, (by_id[child].timestamp, child))
    cyclic = set(by_id) - set(ordered)
    for event_id in sorted(cyclic):
        diagnostics.append(Diagnostic(
            "cycle", event_id, "event participates in or depends on a cycle"
        ))
    # Edge durations form a weighted DAG. Event weights are the observed elapsed
    # time since the earliest causal parent, with roots starting at time zero.
    distance: dict[str, float] = {}
    predecessor: dict[str, str | None] = {}
    for key in ordered:
        event = by_id[key]
        parent_ids = [p for p in parents[key] if p in distance]
        if parent_ids:
            parent = min(parent_ids, key=lambda p: (-distance[p], p))
            distance[key] = distance[parent] + max(0.0, event.timestamp - by_id[parent].timestamp)
            predecessor[key] = parent
        else:
            distance[key] = max(0.0, event.timestamp)
            predecessor[key] = None
    endpoint = min(distance, key=lambda key: (-distance[key], key)) if distance else None
    path: list[str] = []
    cursor = endpoint
    while cursor is not None:
        path.append(cursor)
        cursor = predecessor[cursor]
    path.reverse()
    blocked: dict[str, float] = {}
    ordered_position = {event_id: position for position, event_id in enumerate(ordered)}
    for event in by_id.values():
        if event.kind == "retry" and event.parent_ids and event.parent_ids[0] in by_id:
            failed = by_id[event.parent_ids[0]]
            if failed.kind == "failed":
                next_start = min((candidate.timestamp for candidate in by_id.values()
                                  if candidate.task_id == event.task_id
                                  and candidate.attempt == event.attempt
                                  and candidate.kind == "start"
                                  and ordered_position.get(candidate.event_id, -1)
                                  > ordered_position.get(event.event_id, -1)),
                                 default=event.timestamp)
                blocked[event.task_id] = blocked.get(event.task_id, 0.0) + max(
                    0.0, next_start - event.timestamp)
    return Reconstruction(tuple(by_id[key] for key in ordered),
                          tuple(sorted(diagnostics, key=lambda d: (d.event_id, d.code, d.detail))),
                          tuple(path), distance.get(endpoint, 0.0) if endpoint else 0.0, blocked)


def load_jsonl(lines: list[str], max_events: int = 100_000,
               max_payload_bytes: int = 1_048_576) -> list[Event]:
    if (type(max_events) is not int or max_events < 1
            or type(max_payload_bytes) is not int or max_payload_bytes < 0):
        raise ValueError("limits must be positive")
    if len(lines) > max_events:
        raise ValueError("event_limit_exceeded")
    events = []
    seen: set[str] = set()
    for line_number, line in enumerate(lines, 1):
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"invalid_event_line_{line_number}")
        payload_size = len(json.dumps(value.get("payload"), separators=(",", ":"),
                                       ensure_ascii=False).encode()) if "payload" in value else 0
        if payload_size > max_payload_bytes:
            raise ValueError("payload_size_exceeded")
        event = Event.from_dict(value)
        if event.event_id in seen:
            raise ValueError("duplicate_event_id")
        seen.add(event.event_id)
        events.append(event)
    return events
