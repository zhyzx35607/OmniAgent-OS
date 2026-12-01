"""Deterministic causal merge and bounded late-segment reconciliation."""

from __future__ import annotations

import heapq
import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .model import TraceSegment


@dataclass(frozen=True)
class MergeResult:
    run_id: str | None
    events: tuple[dict[str, Any], ...]
    diagnostics: tuple[dict[str, Any], ...]

    def canonical_jsonl(self) -> str:
        rows = [json.dumps(event, sort_keys=True, separators=(",", ":")) for event in self.events]
        return "\n".join(rows) + ("\n" if rows else "")

    def diagnostics_json(self) -> str:
        return json.dumps(
            {"run_id": self.run_id, "diagnostics": list(self.diagnostics)},
            sort_keys=True,
            indent=2,
        ) + "\n"


def merge_segments(segments: Iterable[TraceSegment], *, late_window: int = 2) -> MergeResult:
    """Merge complete input by causal edges and worker sequence, independent of arrival order.

    ``late_window`` bounds sequence gaps that may be reconciled when a late segment arrives.
    Larger gaps are retained as findings and their present events remain in the output.
    """
    if type(late_window) is not int or late_window < 0:
        raise ValueError("late_window must be a non-negative integer")
    materialized = list(segments)
    diagnostics: list[dict[str, Any]] = []
    runs = sorted({segment.run_id for segment in materialized})
    if len(runs) > 1:
        diagnostics.append({"code": "MULTIPLE_RUNS", "run_ids": runs})
    run_id = runs[0] if len(runs) == 1 else None
    by_worker: dict[str, dict[int, TraceSegment]] = defaultdict(dict)
    for segment in materialized:
        prior = by_worker[segment.worker_id].get(segment.sequence)
        if prior is not None:
            if prior == segment:
                diagnostics.append({"code": "DUPLICATE_SEGMENT", "worker_id": segment.worker_id,
                                    "sequence": segment.sequence})
            else:
                diagnostics.append({"code": "SEGMENT_CONFLICT", "worker_id": segment.worker_id,
                                    "sequence": segment.sequence})
                candidates = [prior, segment]
                by_worker[segment.worker_id][segment.sequence] = min(
                    candidates,
                    key=lambda item: json.dumps(
                        {"run_id": item.run_id, "worker_id": item.worker_id,
                         "sequence": item.sequence, "events": item.events},
                        sort_keys=True, separators=(",", ":"),
                    ),
                )
        else:
            by_worker[segment.worker_id][segment.sequence] = segment
    unique_events: dict[str, dict[str, Any]] = {}
    event_origins: dict[str, tuple[str, int]] = {}
    for worker in sorted(by_worker):
        sequences = sorted(by_worker[worker])
        for previous, current in zip(sequences, sequences[1:], strict=False):
            gap = current - previous - 1
            if gap:
                code = "LATE_SEGMENT_RECONCILED" if gap <= late_window else "SEQUENCE_GAP"
                diagnostics.append({"code": code, "worker_id": worker,
                                    "missing_sequences": list(range(previous + 1, current))})
        for sequence in sequences:
            segment = by_worker[worker][sequence]
            for event in segment.events:
                event_id = event["event_id"]
                if event_id in unique_events:
                    prior = unique_events[event_id]
                    duplicate_code = "DUPLICATE_EVENT" if prior == event else "EVENT_ID_CONFLICT"
                    diagnostics.append({"code": duplicate_code, "event_id": event_id,
                                        "workers": sorted({event_origins[event_id][0], worker})})
                    event_json = json.dumps(event, sort_keys=True, separators=(",", ":"))
                    prior_json = json.dumps(prior, sort_keys=True, separators=(",", ":"))
                    if prior != event and event_json < prior_json:
                        unique_events[event_id] = event
                        event_origins[event_id] = (worker, sequence)
                    continue
                unique_events[event_id] = event
                event_origins[event_id] = (worker, sequence)
    span_events: dict[str, list[str]] = defaultdict(list)
    for event_id, event in unique_events.items():
        span_events[event["span_id"]].append(event_id)
    edges: dict[str, set[str]] = {event_id: set() for event_id in unique_events}
    indegree = dict.fromkeys(unique_events, 0)

    def add_edge(before: str, after: str) -> None:
        if before != after and after not in edges[before]:
            edges[before].add(after)
            indegree[after] += 1

    for worker in sorted(by_worker):
        ordered_ids: list[str] = []
        for sequence in sorted(by_worker[worker]):
            segment = by_worker[worker][sequence]
            ordered_ids.extend(event["event_id"] for event in segment.events
                               if event["event_id"] in unique_events
                               and event_origins[event["event_id"]] == (worker, sequence))
        for before, after in zip(ordered_ids, ordered_ids[1:], strict=False):
            add_edge(before, after)
    for event_id, event in unique_events.items():
        parent = event.get("parent_event_id")
        if parent is not None:
            if parent in unique_events:
                add_edge(parent, event_id)
            else:
                diagnostics.append({"code": "UNRESOLVED_PARENT_EVENT", "event_id": event_id,
                                    "parent_event_id": parent})
        parent_span = event.get("parent_span_id")
        if parent_span is not None:
            parents = span_events.get(parent_span, [])
            if not parents:
                diagnostics.append({"code": "UNRESOLVED_PARENT_SPAN", "event_id": event_id,
                                    "parent_span_id": parent_span})
            else:
                for candidate in parents:
                    add_edge(candidate, event_id)
    heap: list[tuple[tuple[Any, ...], str]] = []

    def key(event_id: str) -> tuple[Any, ...]:
        event = unique_events[event_id]
        worker, sequence = event_origins[event_id]
        return (event.get("timestamp_ns", 0), worker, sequence, event_id)

    for event_id, degree in indegree.items():
        if degree == 0:
            heapq.heappush(heap, (key(event_id), event_id))
    order: list[str] = []
    while heap:
        _, event_id = heapq.heappop(heap)
        order.append(event_id)
        for successor in sorted(edges[event_id]):
            indegree[successor] -= 1
            if indegree[successor] == 0:
                heapq.heappush(heap, (key(successor), successor))
    if len(order) != len(unique_events):
        cyclic = sorted(event_id for event_id, degree in indegree.items() if degree)
        diagnostics.append({"code": "CAUSALITY_CYCLE", "event_ids": cyclic})
        order.extend(event_id for event_id in sorted(unique_events) if event_id not in set(order))
    diagnostics.sort(key=lambda item: (item["code"], json.dumps(item, sort_keys=True)))
    return MergeResult(run_id, tuple(unique_events[event_id] for event_id in order),
                       tuple(diagnostics))
