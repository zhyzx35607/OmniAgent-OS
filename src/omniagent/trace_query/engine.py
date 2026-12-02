"""Deterministic in-memory trace index with bounded ingestion and queries."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path

from .model import Query, TraceRecord


class TraceQueryError(ValueError):
    """Invalid or over-limit trace input."""


def load_jsonl(
    source: str | Path,
    max_records: int = 100_000,
    max_bytes: int = 16_777_216,
) -> tuple[list[TraceRecord], list[dict[str, str]]]:
    data = Path(source).read_bytes()
    if len(data) > max_bytes:
        raise TraceQueryError("trace exceeds byte limit")
    records: list[TraceRecord] = []
    diagnostics: list[dict[str, str]] = []
    seen: set[str] = set()
    for line_number, line in enumerate(data.splitlines(), 1):
        if not line.strip():
            continue
        if len(records) >= max_records:
            raise TraceQueryError("trace exceeds record limit")
        try:
            record = TraceRecord.from_dict(json.loads(line))
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            raise TraceQueryError(f"line {line_number}: {error}") from error
        if record.event_id in seen:
            diagnostics.append({"code": "duplicate_id", "event_id": record.event_id})
            continue
        seen.add(record.event_id)
        records.append(record)
    return records, diagnostics


class TraceIndex:
    def __init__(
        self,
        records: Iterable[TraceRecord],
        initial_diagnostics: Iterable[dict[str, str]] = (),
    ):
        self.records: dict[str, TraceRecord] = {}
        self.diagnostics = list(initial_diagnostics)
        for record in records:
            if record.event_id in self.records:
                self.diagnostics.append({"code": "duplicate_id", "event_id": record.event_id})
            else:
                self.records[record.event_id] = record
        self.children: dict[str, list[str]] = defaultdict(list)
        self.parents: dict[str, list[str]] = defaultdict(list)
        for record in self.records.values():
            if record.parent_id is None:
                continue
            parent = self.records.get(record.parent_id)
            if parent is None:
                self.diagnostics.append(
                    {"code": "missing_parent", "event_id": record.event_id,
                     "parent_id": record.parent_id}
                )
            else:
                if parent.timestamp > record.timestamp:
                    self.diagnostics.append(
                        {"code": "timestamp_inconsistency", "event_id": record.event_id,
                         "parent_id": record.parent_id}
                    )
                self.children[parent.event_id].append(record.event_id)
                self.parents[record.event_id].append(parent.event_id)
        for ids in (*self.children.values(), *self.parents.values()):
            ids.sort()

    def query(self, query: Query | None = None) -> dict:
        query = query or Query()
        rows = [
            record for record in self.records.values()
            if (query.start_time is None or record.timestamp >= query.start_time)
            and (query.end_time is None or record.timestamp <= query.end_time)
            and (not query.agents or record.agent_id in query.agents)
            and (not query.tools or record.tool in query.tools)
            and (not query.outcomes or record.outcome in query.outcomes)
        ]
        rows.sort(key=lambda record: (record.timestamp, record.event_id))
        selected = rows[:query.limit]
        return {
            "records": [record.as_dict() for record in selected],
            "aggregates": {
                "count": len(selected),
                "by_agent": dict(sorted(Counter(r.agent_id for r in selected).items())),
                "by_tool": dict(sorted(Counter(r.tool or "none" for r in selected).items())),
                "by_outcome": dict(sorted(Counter(r.outcome for r in selected).items())),
            },
            "truncated": len(rows) > len(selected),
        }

    def critical_path(self) -> dict:
        indegree = {event_id: len(self.parents[event_id]) for event_id in self.records}
        ready = sorted(
            (self.records[key].timestamp, key)
            for key, degree in indegree.items()
            if degree == 0
        )
        ordered: list[str] = []
        while ready:
            _, event_id = ready.pop(0)
            ordered.append(event_id)
            for child_id in self.children[event_id]:
                indegree[child_id] -= 1
                if indegree[child_id] == 0:
                    ready.append((self.records[child_id].timestamp, child_id))
                    ready.sort()
        if len(ordered) != len(self.records):
            raise TraceQueryError("trace graph contains a cycle")
        costs: dict[str, float] = {}
        paths: dict[str, tuple[str, ...]] = {}
        for event_id in ordered:
            record = self.records[event_id]
            finish = record.end_time if record.end_time is not None else record.timestamp
            weight = finish - record.timestamp
            options = [(costs[parent], paths[parent]) for parent in self.parents[event_id]]
            best_cost, best_path = min(
                options, default=(0.0, ()), key=lambda item: (-item[0], item[1])
            )
            costs[event_id] = best_cost + weight
            paths[event_id] = best_path + (event_id,)
        end = min(costs, key=lambda key: (-costs[key], paths[key]), default=None)
        return {
            "duration": costs[end] if end else 0.0,
            "event_ids": list(paths[end]) if end else [],
            "topological_order": ordered,
        }
