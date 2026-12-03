"""Validated graph queries over immutable agent trace events."""

from __future__ import annotations

import heapq
from collections import defaultdict
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from .model import TraceEvent


@dataclass(frozen=True, slots=True)
class CriticalPath:
    duration_ns: int
    span_ids: tuple[str, ...]
    event_ids: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "duration_ns": self.duration_ns,
            "span_ids": list(self.span_ids),
            "event_ids": list(self.event_ids),
        }


@dataclass(frozen=True, slots=True)
class FanOut:
    parent_span_id: str | None
    child_count: int
    child_span_ids: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "parent_span_id": self.parent_span_id,
            "child_count": self.child_count,
            "child_span_ids": list(self.child_span_ids),
        }


@dataclass(frozen=True, slots=True)
class ToolFailure:
    run_id: str
    step_id: str
    tool_name: str
    attempt: int
    span_id: str
    failure: dict[str, Any]
    retries_for_tool: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "step_id": self.step_id,
            "tool_name": self.tool_name,
            "attempt": self.attempt,
            "span_id": self.span_id,
            "failure": self.failure,
            "retries_for_tool": self.retries_for_tool,
        }


@dataclass(frozen=True, slots=True)
class LatencyDecomposition:
    run_elapsed_ns: int
    wall_elapsed_ns: int
    active_span_ns: int
    tool_attempt_ns: int
    retry_wait_ns: int
    wall_clock_adjustment_ns: int
    completed_span_count: int
    completed_attempt_count: int

    def as_dict(self) -> dict[str, int]:
        return {
            "run_elapsed_ns": self.run_elapsed_ns,
            "wall_elapsed_ns": self.wall_elapsed_ns,
            "active_span_ns": self.active_span_ns,
            "tool_attempt_ns": self.tool_attempt_ns,
            "retry_wait_ns": self.retry_wait_ns,
            "wall_clock_adjustment_ns": self.wall_clock_adjustment_ns,
            "completed_span_count": self.completed_span_count,
            "completed_attempt_count": self.completed_attempt_count,
        }


@dataclass(slots=True)
class _Span:
    start: TraceEvent
    finish: TraceEvent | None
    parent_span_id: str | None


@dataclass(slots=True)
class _Attempt:
    start: TraceEvent
    finish: TraceEvent | None


def _events(events: Iterable[TraceEvent]) -> list[TraceEvent]:
    materialized = list(events)
    if any(not isinstance(event, TraceEvent) for event in materialized):
        raise ValueError("events must contain only TraceEvent values")
    return materialized


def _interval_union_length(intervals: Iterable[tuple[int, int]], start: int, end: int) -> int:
    clipped = sorted(
        (max(start, left), min(end, right))
        for left, right in intervals
        if max(start, left) < min(end, right)
    )
    total = 0
    current_start: int | None = None
    current_end = 0
    for left, right in clipped:
        if current_start is None:
            current_start, current_end = left, right
        elif left <= current_end:
            current_end = max(current_end, right)
        else:
            total += current_end - current_start
            current_start, current_end = left, right
    if current_start is not None:
        total += current_end - current_start
    return total


def _index_trace(
    events: Iterable[TraceEvent], *, allow_open: bool
) -> tuple[
    list[TraceEvent],
    dict[str, _Span],
    dict[tuple[str, str, int], _Attempt],
    dict[str, set[str]],
    dict[str, set[str]],
]:
    trace = _events(events)
    if not trace:
        raise ValueError("trace must contain at least one event")
    run_ids = {event.run_id for event in trace}
    if len(run_ids) != 1:
        raise ValueError("trace events must belong to one run")
    if len({event.event_id for event in trace}) != len(trace):
        raise ValueError("event_id values must be unique")
    if len({event.sequence for event in trace}) != len(trace):
        raise ValueError("sequence values must be unique")
    ordered = sorted(trace, key=lambda event: (event.sequence, event.event_id))

    run_starts = [event for event in ordered if event.event_type == "run_started"]
    run_finishes = [event for event in ordered if event.event_type == "run_finished"]
    if len(run_starts) > 1 or len(run_finishes) > 1:
        raise ValueError("a run may start and finish at most once")
    if not run_starts:
        raise ValueError("a trace requires one run_started")
    if not allow_open and not run_finishes:
        raise ValueError("a complete trace requires one run_finished")
    if run_starts and run_starts[0] is not ordered[0]:
        raise ValueError("run_started must have the lowest sequence")
    if run_finishes and run_finishes[0] is not ordered[-1]:
        raise ValueError("run_finished must have the highest sequence")
    if run_starts and run_finishes and run_starts[0].sequence >= run_finishes[0].sequence:
        raise ValueError("run_finished must follow run_started")

    step_starts: dict[str, TraceEvent] = {}
    step_finishes: dict[str, TraceEvent] = {}
    spans: dict[str, _Span] = {}
    attempts: dict[tuple[str, str, int], _Attempt] = {}

    # Index lifecycle starts first so arrival order does not affect reference checks.
    for event in ordered:
        if event.event_type == "step_started":
            assert event.step_id is not None
            if event.step_id in step_starts:
                raise ValueError(f"step {event.step_id!r} starts more than once")
            step_starts[event.step_id] = event
        elif event.event_type == "span_started":
            assert event.span_id is not None
            if event.span_id in spans:
                raise ValueError(f"span {event.span_id!r} starts more than once")
            spans[event.span_id] = _Span(event, None, event.parent_span_id)
        elif event.event_type == "tool_attempt_started":
            assert event.step_id is not None and event.tool_name is not None
            assert event.attempt is not None
            key = (event.step_id, event.tool_name, event.attempt)
            if key in attempts:
                raise ValueError(f"tool attempt {key!r} starts more than once")
            attempts[key] = _Attempt(event, None)

    # Validate causal references, span/step ownership and complete lifecycle pairs.
    by_id = {event.event_id: event for event in ordered}
    for event in ordered:
        for linked_id in event.causal_links:
            if linked_id not in by_id:
                raise ValueError(f"event {event.event_id} links to missing event {linked_id}")
        if event.step_id is not None:
            step_start = step_starts.get(event.step_id)
            if step_start is None or step_start.sequence > event.sequence:
                raise ValueError(f"event {event.event_id} has no prior step_started")
        if event.span_id is not None and event.event_type != "span_started":
            span = spans.get(event.span_id)
            if span is None or span.start.sequence >= event.sequence:
                raise ValueError(f"event {event.event_id} has no prior span_started")
            if span.start.step_id != event.step_id:
                raise ValueError(f"event {event.event_id} changes its span step_id")
            if event.parent_span_id is not None and event.parent_span_id != span.parent_span_id:
                raise ValueError(f"event {event.event_id} changes its parent_span_id")
        if event.event_type == "step_finished":
            assert event.step_id is not None
            start = step_starts.get(event.step_id)
            if start is None or start.sequence >= event.sequence:
                raise ValueError(f"step {event.step_id!r} finishes without a prior start")
            if event.step_id in step_finishes:
                raise ValueError(f"step {event.step_id!r} finishes more than once")
            step_finishes[event.step_id] = event
        elif event.event_type == "span_finished":
            assert event.span_id is not None
            span = spans.get(event.span_id)
            if span is None or span.start.sequence >= event.sequence:
                raise ValueError(f"span {event.span_id!r} finishes without a prior start")
            if span.finish is not None:
                raise ValueError(f"span {event.span_id!r} finishes more than once")
            if event.step_id != span.start.step_id:
                raise ValueError(f"span {event.span_id!r} changes its step_id")
            span.finish = event
        elif event.event_type == "tool_attempt_finished":
            assert event.step_id is not None and event.tool_name is not None
            assert event.attempt is not None
            key = (event.step_id, event.tool_name, event.attempt)
            attempt = attempts.get(key)
            if attempt is None or attempt.start.sequence >= event.sequence:
                raise ValueError(f"tool attempt {key!r} finishes without a prior start")
            if attempt.finish is not None:
                raise ValueError(f"tool attempt {key!r} finishes more than once")
            if attempt.start.span_id != event.span_id:
                raise ValueError(f"tool attempt {key!r} changes its span_id")
            attempt.finish = event

    for step_id, start in step_starts.items():
        finish = step_finishes.get(step_id)
        if finish is None:
            if not allow_open or run_finishes:
                raise ValueError(f"step {step_id!r} has no step_finished")
        elif finish.monotonic_ns < start.monotonic_ns:
            raise ValueError(f"step {step_id!r} has a negative monotonic duration")
    for span_id, span in spans.items():
        parent_id = span.parent_span_id
        if parent_id is not None:
            parent = spans.get(parent_id)
            if parent is None or parent.start.sequence >= span.start.sequence:
                raise ValueError(f"span {span_id!r} has no prior parent span {parent_id!r}")
            if parent.start.step_id != span.start.step_id:
                raise ValueError(f"span {span_id!r} has a parent in a different step")
            if parent.finish is not None and (
                span.finish is None or parent.finish.sequence <= span.finish.sequence
            ):
                raise ValueError(f"parent span {parent_id!r} finishes before child {span_id!r}")
        if span.finish is None:
            step_finish = step_finishes.get(span.start.step_id or "")
            if not allow_open or run_finishes or step_finish is not None:
                raise ValueError(f"span {span_id!r} has no span_finished")
        elif span.finish.monotonic_ns < span.start.monotonic_ns:
            raise ValueError(f"span {span_id!r} has a negative monotonic duration")
        step_finish = step_finishes.get(span.start.step_id or "")
        if step_finish is not None and span.finish is not None:
            if span.finish.sequence > step_finish.sequence:
                raise ValueError(f"span {span_id!r} finishes after its step")
    for key, attempt in attempts.items():
        if attempt.finish is None:
            step_finish = step_finishes.get(key[0])
            if not allow_open or run_finishes or step_finish is not None:
                raise ValueError(f"tool attempt {key!r} has no tool_attempt_finished")
        elif attempt.finish.monotonic_ns < attempt.start.monotonic_ns:
            raise ValueError(f"tool attempt {key!r} has a negative monotonic duration")
        span = spans.get(attempt.start.span_id or "")
        if span is None:
            raise ValueError(f"tool attempt {key!r} references an unknown span")
        if span.start.sequence >= attempt.start.sequence:
            raise ValueError(f"tool attempt {key!r} starts before its span")
        if span.finish is not None and (
            attempt.finish is None or span.finish.sequence <= attempt.finish.sequence
        ):
            raise ValueError(f"span {span.start.span_id!r} finishes before tool attempt {key!r}")
        step_finish = step_finishes.get(key[0])
        if step_finish is not None and attempt.finish is not None:
            if attempt.finish.sequence > step_finish.sequence:
                raise ValueError(f"tool attempt {key!r} finishes after its step")

    for step_id in step_finishes:
        for event in ordered:
            if event.step_id == step_id and event.sequence > step_finishes[step_id].sequence:
                raise ValueError(f"step {step_id!r} has events after step_finished")
    for span_id, span in spans.items():
        if span.finish is None:
            continue
        for event in ordered:
            if event.span_id == span_id and event.sequence > span.finish.sequence:
                raise ValueError(f"span {span_id!r} has events after span_finished")
    for key, attempt in attempts.items():
        if attempt.finish is None:
            continue
        for event in ordered:
            if (
                event.event_type.startswith("tool_attempt_")
                and event.step_id == key[0]
                and event.tool_name == key[1]
                and event.attempt == key[2]
                and event.sequence > attempt.finish.sequence
            ):
                raise ValueError(f"tool attempt {key!r} has events after it finishes")

    attempts_by_tool: dict[tuple[str, str], set[int]] = defaultdict(set)
    for step_id, tool_name, attempt_number in attempts:
        attempts_by_tool[(step_id, tool_name)].add(attempt_number)
    for key, numbers in attempts_by_tool.items():
        if numbers != set(range(1, max(numbers) + 1)):
            raise ValueError(f"tool attempts for {key!r} must be numbered consecutively from one")
        for attempt_number in sorted(numbers)[1:]:
            previous = attempts[(*key, attempt_number - 1)]
            current = attempts[(*key, attempt_number)]
            if previous.finish is None or previous.finish.terminal_state != "failed":
                raise ValueError(
                    f"tool attempt {key + (attempt_number,)!r} has no failed retry cause"
                )
            if (
                previous.finish.sequence >= current.start.sequence
                or previous.finish.monotonic_ns > current.start.monotonic_ns
            ):
                raise ValueError(f"tool attempts for {key!r} overlap or reverse monotonic time")

    edges, outgoing = _dependency_graph(ordered, spans, attempts, step_starts, step_finishes)
    _topological_ids(ordered, edges, outgoing)  # Also rejects cycles before query use.
    return ordered, spans, attempts, edges, outgoing


def validate_trace(events: Iterable[TraceEvent], *, allow_open: bool = False) -> None:
    """Validate run, lifecycle, parent, causal, and terminal-state semantics.

    ``allow_open`` accepts a live or crash-truncated suffix only when unfinished spans,
    steps, attempts, or the run itself are still open. It never accepts broken references.
    """
    _index_trace(events, allow_open=allow_open)


def _dependency_graph(
    events: list[TraceEvent],
    spans: dict[str, _Span],
    attempts: dict[tuple[str, str, int], _Attempt],
    step_starts: dict[str, TraceEvent],
    step_finishes: dict[str, TraceEvent],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    by_id = {event.event_id: event for event in events}
    edges = {event.event_id: set() for event in events}
    outgoing = {event.event_id: set() for event in events}

    def add(before: TraceEvent, after: TraceEvent) -> None:
        if before.event_id == after.event_id:
            return
        edges[after.event_id].add(before.event_id)
        outgoing[before.event_id].add(after.event_id)

    by_step: dict[str, list[TraceEvent]] = defaultdict(list)
    by_span: dict[str, list[TraceEvent]] = defaultdict(list)
    for event in events:
        if event.step_id is not None:
            by_step[event.step_id].append(event)
        if event.span_id is not None:
            by_span[event.span_id].append(event)
        for linked_id in event.causal_links:
            add(by_id[linked_id], event)

    run_start = next((event for event in events if event.event_type == "run_started"), None)
    run_finish = next((event for event in events if event.event_type == "run_finished"), None)
    if run_start:
        for event in events:
            add(run_start, event)
    if run_finish:
        for event in events:
            add(event, run_finish)

    for step_id, start in step_starts.items():
        for event in by_step[step_id]:
            add(start, event)
    for step_id, finish in step_finishes.items():
        for event in by_step[step_id]:
            add(event, finish)
    for span_id, span in spans.items():
        span_events = by_span[span_id]
        for event in span_events:
            add(span.start, event)
            if span.finish:
                add(event, span.finish)
        if span.parent_span_id is not None:
            parent = spans[span.parent_span_id]
            add(parent.start, span.start)
            if parent.finish and span.finish:
                add(span.finish, parent.finish)

    for attempt in attempts.values():
        if attempt.finish:
            add(attempt.start, attempt.finish)
    for span_id, span in spans.items():
        if span.finish is None:
            continue
        for attempt in attempts.values():
            if attempt.start.span_id == span_id:
                add(attempt.start, span.finish)
                if attempt.finish:
                    add(attempt.finish, span.finish)

    # Each span is a serial interval even when its surrounding step has parallel branches.
    for span_events in by_span.values():
        ordered_span = sorted(span_events, key=lambda event: (event.sequence, event.event_id))
        for before, after in zip(ordered_span, ordered_span[1:], strict=False):
            add(before, after)
    for attempt in attempts.values():
        if attempt.finish:
            add(attempt.start, attempt.finish)
    return edges, outgoing


def _topological_ids(
    events: list[TraceEvent],
    predecessors: dict[str, set[str]],
    outgoing: dict[str, set[str]],
) -> list[str]:
    by_id = {event.event_id: event for event in events}
    remaining = {event_id: len(parent_ids) for event_id, parent_ids in predecessors.items()}
    ready = [
        (by_id[event_id].sequence, event_id)
        for event_id, degree in remaining.items()
        if degree == 0
    ]
    heapq.heapify(ready)
    ordered: list[str] = []
    while ready:
        _, event_id = heapq.heappop(ready)
        ordered.append(event_id)
        for child in sorted(outgoing[event_id]):
            remaining[child] -= 1
            if remaining[child] == 0:
                heapq.heappush(ready, (by_id[child].sequence, child))
    if len(ordered) != len(events):
        cyclic = sorted(set(by_id) - set(ordered))
        raise ValueError(f"causal graph contains a cycle at {cyclic[0]}")
    return ordered


def deterministic_topological_order(events: Iterable[TraceEvent]) -> tuple[TraceEvent, ...]:
    """Return a stable Kahn topological order, using sequence then ID for ties."""
    ordered, spans, attempts, edges, outgoing = _index_trace(events, allow_open=True)
    del spans, attempts
    by_id = {event.event_id: event for event in ordered}
    return tuple(by_id[event_id] for event_id in _topological_ids(ordered, edges, outgoing))


def _span_intervals(
    spans: dict[str, _Span], attempts: dict[tuple[str, str, int], _Attempt]
) -> tuple[dict[str, tuple[int, int]], dict[str, int], dict[str, int]]:
    intervals = {
        span_id: (span.start.monotonic_ns, span.finish.monotonic_ns)
        for span_id, span in spans.items()
        if span.finish is not None
    }
    tool_intervals = {
        attempt.start.event_id: (attempt.start.monotonic_ns, attempt.finish.monotonic_ns)
        for attempt in attempts.values()
        if attempt.finish is not None
    }
    inclusive = {span_id: max(0, end - start) for span_id, (start, end) in intervals.items()}
    own: dict[str, int] = {}
    for span_id, (start, end) in intervals.items():
        nested = [
            intervals[child_id]
            for child_id, child in spans.items()
            if child.parent_span_id == span_id and child_id in intervals
        ]
        tools = [
            interval
            for attempt in attempts.values()
            if attempt.finish is not None and attempt.start.span_id == span_id
            for interval in (tool_intervals[attempt.start.event_id],)
        ]
        occupied = _interval_union_length((*nested, *tools), start, end)
        own[span_id] = max(0, inclusive[span_id] - occupied)
    tool_durations = {
        attempt.start.event_id: max(0, attempt.finish.monotonic_ns - attempt.start.monotonic_ns)
        for attempt in attempts.values()
        if attempt.finish is not None
    }
    return intervals, own, tool_durations


def critical_path(events: Iterable[TraceEvent]) -> CriticalPath:
    """Compute the longest dependency path using monotonic exclusive-work durations."""
    ordered, spans, attempts, predecessors, outgoing = _index_trace(events, allow_open=True)
    _, own_span_time, tool_time = _span_intervals(spans, attempts)
    by_id = {event.event_id: event for event in ordered}
    weights = {event.event_id: 0 for event in ordered}
    for span_id, span in spans.items():
        if span.finish is not None and span_id in own_span_time:
            weights[span.finish.event_id] += own_span_time[span_id]
    for attempt in attempts.values():
        if attempt.finish is not None:
            weights[attempt.finish.event_id] += tool_time[attempt.start.event_id]

    topo = _topological_ids(ordered, predecessors, outgoing)
    best: dict[str, int] = {}
    paths: dict[str, tuple[str, ...]] = {}
    for event_id in topo:
        parent_ids = predecessors[event_id]
        candidates = [
            (best[parent_id], paths[parent_id])
            for parent_id in parent_ids
            if parent_id in best
        ]
        if candidates:
            parent_duration, parent_path = min(candidates, key=lambda item: (-item[0], item[1]))
            base_duration = parent_duration
            base_path = parent_path
        else:
            base_duration, base_path = 0, ()
        best[event_id] = base_duration + weights[event_id]
        paths[event_id] = base_path + (event_id,)
    if not best:
        return CriticalPath(0, (), ())
    best_id = min(best, key=lambda event_id: (-best[event_id], paths[event_id]))
    path_ids = paths[best_id]
    path_spans = tuple(
        dict.fromkeys(
            by_id[event_id].span_id
            for event_id in path_ids
            if by_id[event_id].span_id is not None
        )
    )
    return CriticalPath(best[best_id], path_spans, path_ids)


def fan_out(events: Iterable[TraceEvent]) -> tuple[FanOut, ...]:
    """Count direct child spans per parent, including the run-level root branch."""
    _, spans, _, _, _ = _index_trace(events, allow_open=True)
    children: dict[str | None, list[str]] = defaultdict(list)
    for span_id, span in spans.items():
        children[span.parent_span_id].append(span_id)
    return tuple(
        FanOut(parent, len(child_ids), tuple(sorted(child_ids)))
        for parent, child_ids in sorted(
            children.items(), key=lambda item: (item[0] is None, item[0] or "")
        )
    )


def failed_tool_attribution(events: Iterable[TraceEvent]) -> tuple[ToolFailure, ...]:
    """List failed tool attempts with their provenance and retry context."""
    ordered, _, attempts, _, _ = _index_trace(events, allow_open=True)
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for step_id, tool_name, _ in attempts:
        counts[(step_id, tool_name)] += 1
    failures = []
    for event in ordered:
        if event.event_type != "tool_attempt_finished" or event.terminal_state != "failed":
            continue
        assert event.step_id is not None
        assert event.tool_name is not None
        assert event.attempt is not None
        assert event.span_id is not None
        assert event.failure is not None
        failures.append(
            ToolFailure(
                event.run_id,
                event.step_id,
                event.tool_name,
                event.attempt,
                event.span_id,
                deepcopy(event.failure),
                max(0, counts[(event.step_id, event.tool_name)] - 1),
            )
        )
    return tuple(failures)


def latency_decomposition(events: Iterable[TraceEvent]) -> LatencyDecomposition:
    """Decompose run, span, tool, and retry time from monotonic clocks.

    Wall-clock duration is reported separately. Its signed difference from monotonic
    elapsed time exposes clock jumps without letting them distort duration queries.
    """
    ordered, spans, attempts, _, _ = _index_trace(events, allow_open=True)
    intervals, own_span_time, tool_time = _span_intervals(spans, attempts)
    run_start = next((event for event in ordered if event.event_type == "run_started"), None)
    run_finish = next((event for event in ordered if event.event_type == "run_finished"), None)
    run_elapsed = (
        max(0, run_finish.monotonic_ns - run_start.monotonic_ns)
        if run_start is not None and run_finish is not None
        else 0
    )
    wall_delta = (
        run_finish.wall_time_ns - run_start.wall_time_ns
        if run_start is not None and run_finish is not None
        else 0
    )
    wall_elapsed = max(0, wall_delta)
    by_tool: dict[tuple[str, str], list[_Attempt]] = defaultdict(list)
    for (step_id, tool_name, _), attempt in attempts.items():
        by_tool[(step_id, tool_name)].append(attempt)
    retry_wait = 0
    for values in by_tool.values():
        sorted_attempts = sorted(values, key=lambda item: item.start.attempt or 0)
        for previous, current in zip(sorted_attempts, sorted_attempts[1:], strict=False):
            if (
                previous.finish is not None
                and previous.finish.terminal_state == "failed"
                and previous.finish.monotonic_ns <= current.start.monotonic_ns
            ):
                retry_wait += current.start.monotonic_ns - previous.finish.monotonic_ns
    return LatencyDecomposition(
        run_elapsed_ns=run_elapsed,
        wall_elapsed_ns=wall_elapsed,
        active_span_ns=sum(own_span_time.values()),
        tool_attempt_ns=sum(tool_time.values()),
        retry_wait_ns=retry_wait,
        wall_clock_adjustment_ns=wall_delta - run_elapsed,
        completed_span_count=len(intervals),
        completed_attempt_count=len(tool_time),
    )

