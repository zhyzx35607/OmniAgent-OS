"""Deterministic bounded reconstruction of distributed causal event graphs."""

from __future__ import annotations

import heapq
from collections import defaultdict

from .model import Diagnostic, Reconstruction, TaskTiming, TraceEvent


def reconstruct(events: list[TraceEvent]) -> Reconstruction:
    """Topologically order events and derive retry-aware task timing summaries."""
    by_id: dict[str, TraceEvent] = {}
    diagnostics: list[Diagnostic] = []
    for event in events:
        if event.event_id in by_id:
            diagnostics.append(
                Diagnostic("duplicate_event", event.event_id, "event id is repeated")
            )
        else:
            by_id[event.event_id] = event
    run_ids = {event.run_id for event in by_id.values()}
    if len(run_ids) > 1:
        diagnostics.append(
            Diagnostic(
                "mixed_runs",
                events[0].event_id if events else "",
                "events contain multiple run ids",
            )
        )
    outgoing: dict[str, list[str]] = defaultdict(list)
    indegree = {event_id: 0 for event_id in by_id}
    for event in by_id.values():
        for parent_id in event.parent_ids:
            parent = by_id.get(parent_id)
            if parent is None:
                diagnostics.append(
                    Diagnostic("orphan_event", event.event_id, f"missing parent {parent_id}")
                )
                continue
            if parent.timestamp > event.timestamp:
                diagnostics.append(
                    Diagnostic(
                        "timestamp_inconsistency",
                        event.event_id,
                        f"parent {parent_id} timestamp is later",
                    )
                )
            outgoing[parent_id].append(event.event_id)
            indegree[event.event_id] += 1
    ready = [
        (by_id[event_id].timestamp, event_id)
        for event_id, degree in indegree.items()
        if degree == 0
    ]
    heapq.heapify(ready)
    ordered: list[TraceEvent] = []
    while ready:
        _, event_id = heapq.heappop(ready)
        ordered.append(by_id[event_id])
        for child_id in sorted(outgoing[event_id]):
            indegree[child_id] -= 1
            if indegree[child_id] == 0:
                heapq.heappush(ready, (by_id[child_id].timestamp, child_id))
    if len(ordered) < len(by_id):
        cyclic = sorted(set(by_id) - {event.event_id for event in ordered})
        diagnostics.append(Diagnostic("cycle", cyclic[0], f"cyclic events: {', '.join(cyclic)}"))
        ordered.extend(by_id[event_id] for event_id in cyclic)

    task_events: dict[str, list[TraceEvent]] = defaultdict(list)
    for event in ordered:
        task_events[event.task_id].append(event)
    durations: dict[str, float] = {}
    blocked: dict[str, float] = {}
    dependencies: dict[str, set[str]] = defaultdict(set)
    for task_id, task_log in task_events.items():
        starts: dict[int, float] = {}
        spans: list[tuple[float, float]] = []
        for event in sorted(
            task_log, key=lambda item: (item.timestamp, item.attempt, item.event_id)
        ):
            kind = event.kind.lower()
            if kind in {"start", "task_start", "attempt_start", "worker_start"}:
                starts[event.attempt] = event.timestamp
                if event.attempt > 1:
                    retry_starts = [
                        candidate.timestamp
                        for candidate in task_log
                        if candidate.kind.lower() in {"retry", "retry_scheduled"}
                        and candidate.timestamp <= event.timestamp
                    ]
                    if retry_starts:
                        blocked[task_id] = blocked.get(task_id, 0.0) + max(
                            0.0, event.timestamp - max(retry_starts)
                        )
            elif kind in {"end", "task_end", "attempt_end", "complete", "failed", "failure"}:
                start = starts.pop(event.attempt, None)
                if start is not None:
                    spans.append((start, max(start, event.timestamp)))
            for parent_id in event.parent_ids:
                parent = by_id.get(parent_id)
                if parent and parent.task_id != task_id:
                    dependencies[task_id].add(parent.task_id)
        durations[task_id] = sum(end - start for start, end in spans)

    memo: dict[str, float] = {}

    def path(task_id: str, visiting: set[str]) -> float:
        if task_id in memo:
            return memo[task_id]
        if task_id in visiting:
            return durations.get(task_id, 0.0)
        parent_path = max(
            (path(parent, visiting | {task_id}) for parent in dependencies[task_id]), default=0.0
        )
        memo[task_id] = parent_path + durations.get(task_id, 0.0) + blocked.get(task_id, 0.0)
        return memo[task_id]

    for task_id in sorted(task_events):
        path(task_id, set())
    timings = tuple(
        TaskTiming(
            task_id,
            durations.get(task_id, 0.0) + blocked.get(task_id, 0.0),
            blocked.get(task_id, 0.0),
        )
        for task_id in sorted(task_events)
    )
    total = max(memo.values(), default=0.0)
    return Reconstruction(tuple(ordered), tuple(diagnostics), timings, total)
