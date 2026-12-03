"""Append, merge, validate, import, export, and query causal run histories."""

from __future__ import annotations

import heapq
import json
from collections.abc import Iterable
from dataclasses import dataclass

from .model import Event, canonical_json

MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_EVENTS = 100_000


@dataclass(frozen=True, order=True)
class Diagnostic:
    code: str
    event_id: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "event_id": self.event_id, "detail": self.detail}


@dataclass(frozen=True)
class ImportResult:
    events: tuple[Event, ...]
    diagnostics: tuple[Diagnostic, ...]


class CausalLedger:
    def __init__(self, events: Iterable[Event] = ()) -> None:
        self._events: dict[str, Event] = {}
        self.merge(events)

    def append(self, event: Event) -> bool:
        if not isinstance(event, Event):
            raise TypeError("ledger accepts Event instances")
        previous = self._events.get(event.event_id)
        if previous is not None:
            if previous != event:
                raise ValueError(f"duplicate_id_conflict:{event.event_id}")
            return False
        self.merge((event,))
        return True

    def merge(self, events: Iterable[Event]) -> int:
        incoming = tuple(events)
        if any(not isinstance(event, Event) for event in incoming):
            raise TypeError("ledger accepts Event instances")
        candidate = dict(self._events)
        for event in incoming:
            previous = candidate.get(event.event_id)
            if previous is not None and previous != event:
                raise ValueError(f"duplicate_id_conflict:{event.event_id}")
            candidate[event.event_id] = event
        self._events = candidate
        return len(incoming)

    def events(self) -> tuple[Event, ...]:
        return tuple(self._events[key] for key in sorted(self._events))

    def validate(self) -> tuple[Diagnostic, ...]:
        events = self._events
        diagnostics: list[Diagnostic] = []
        children: dict[str, list[str]] = {key: [] for key in events}
        indegree = {key: 0 for key in events}
        for event in events.values():
            for reference in event.parents:
                parent = events.get(reference.event_id)
                if parent is None:
                    diagnostics.append(Diagnostic("missing_parent", event.event_id,
                                                   reference.event_id))
                    continue
                if parent.run_id != event.run_id:
                    diagnostics.append(Diagnostic("cross_run_parent", event.event_id,
                                                   reference.event_id))
                if (parent.run_id, parent.actor_type, parent.actor_id) == (
                    event.run_id, event.actor_type, event.actor_id
                ) and parent.sequence >= event.sequence:
                    diagnostics.append(Diagnostic(
                        "invalid_transition", event.event_id,
                        f"parent {reference.event_id} is not an earlier actor sequence"))
                children[parent.event_id].append(event.event_id)
                indegree[event.event_id] += 1
        ready = [key for key, degree in indegree.items() if degree == 0]
        heapq.heapify(ready)
        ordered: list[str] = []
        while ready:
            current = heapq.heappop(ready)
            ordered.append(current)
            for child in sorted(children[current]):
                indegree[child] -= 1
                if indegree[child] == 0:
                    heapq.heappush(ready, child)
        for event_id in sorted(set(events) - set(ordered)):
            diagnostics.append(Diagnostic("cycle", event_id, "event is in or depends on a cycle"))

        by_actor: dict[tuple[str, str, str], list[Event]] = {}
        for event in events.values():
            by_actor.setdefault((event.run_id, event.actor_type, event.actor_id), []).append(event)
        lifecycle_kinds = {
            "orchestrator": ("run_started", "run_finished"),
            "agent": ("agent_started", "agent_finished"),
            "tool": ("tool_started", "tool_finished"),
        }
        for (_, actor_type, actor_id), actor_events in sorted(by_actor.items()):
            ordered_actor = sorted(actor_events, key=lambda item: (item.sequence, item.event_id))
            seen_sequences: set[int] = set()
            previous: Event | None = None
            started = False
            finished = False
            start_kind, finish_kind = lifecycle_kinds[actor_type]
            for event in ordered_actor:
                if event.sequence in seen_sequences:
                    diagnostics.append(Diagnostic("duplicate_sequence", event.event_id,
                                                   f"actor {actor_id} sequence {event.sequence}"))
                seen_sequences.add(event.sequence)
                if previous is None and event.sequence != 1:
                    diagnostics.append(Diagnostic(
                        "sequence_gap", event.event_id,
                        f"expected 1, found {event.sequence}"))
                if previous is not None:
                    if event.sequence != previous.sequence + 1:
                        diagnostics.append(Diagnostic(
                            "sequence_gap", event.event_id,
                            f"expected {previous.sequence + 1}, found {event.sequence}"))
                    if previous.event_id not in {p.event_id for p in event.parents}:
                        diagnostics.append(Diagnostic(
                            "invalid_transition", event.event_id,
                            f"sequence {event.sequence} does not reference previous actor event"))
                    if finished:
                        diagnostics.append(Diagnostic(
                            "invalid_transition", event.event_id,
                            f"actor {actor_id} emitted an event after {finish_kind}"))
                if event.kind.value == start_kind:
                    if started or finished:
                        diagnostics.append(Diagnostic(
                            "invalid_transition", event.event_id,
                            f"actor {actor_id} emitted {start_kind} more than once"))
                    started = True
                elif event.kind.value == finish_kind:
                    if not started or finished:
                        diagnostics.append(Diagnostic(
                            "invalid_transition", event.event_id,
                            f"actor {actor_id} emitted {finish_kind} without one active start"))
                    finished = True
                previous = event
        return tuple(sorted(diagnostics))

    def causal_order(self, run_id: str | None = None) -> tuple[Event, ...]:
        selected = {key: event for key, event in self._events.items()
                    if run_id is None or event.run_id == run_id}
        indegree = {key: 0 for key in selected}
        children: dict[str, list[str]] = {key: [] for key in selected}
        for event in selected.values():
            for parent in event.parents:
                if parent.event_id in selected:
                    children[parent.event_id].append(event.event_id)
                    indegree[event.event_id] += 1
        ready = [key for key, degree in indegree.items() if degree == 0]
        heapq.heapify(ready)
        result: list[Event] = []
        while ready:
            current = heapq.heappop(ready)
            result.append(selected[current])
            for child in sorted(children[current]):
                indegree[child] -= 1
                if indegree[child] == 0:
                    heapq.heappush(ready, child)
        if len(result) != len(selected):
            raise ValueError(f"causal_order: cycle detected in run {run_id!r}")
        return tuple(result)

    def timeline(self, run_id: str) -> dict[str, tuple[Event, ...]]:
        grouped: dict[str, list[Event]] = {}
        for event in self.causal_order(run_id):
            grouped.setdefault(event.actor_id, []).append(event)
        return {actor: tuple(grouped[actor]) for actor in sorted(grouped)}

    def export_jsonl(self, run_id: str | None = None) -> bytes:
        events = (event for event in self.events() if run_id is None or event.run_id == run_id)
        return b"".join(canonical_json(event.to_dict()) + b"\n" for event in events)


def export_jsonl(events: Iterable[Event]) -> bytes:
    return CausalLedger(events).export_jsonl()


def import_jsonl(data: str | bytes, *, max_input_bytes: int = MAX_INPUT_BYTES,
                 max_events: int = MAX_EVENTS) -> ImportResult:
    if type(max_input_bytes) is not int or max_input_bytes < 1:
        raise ValueError("max_input_bytes must be positive")
    if type(max_events) is not int or max_events < 1:
        raise ValueError("max_events must be positive")
    try:
        raw = data.encode("utf-8") if isinstance(data, str) else data
    except UnicodeEncodeError as error:
        return ImportResult((), (Diagnostic("invalid_encoding", "", str(error)),))
    if not isinstance(raw, bytes):
        raise TypeError("JSONL input must be text or bytes")
    if len(raw) > max_input_bytes:
        return ImportResult((), (Diagnostic("input_limit", "", "input exceeds byte limit"),))
    events: list[Event] = []
    diagnostics: list[Diagnostic] = []
    seen: dict[str, Event] = {}
    lines = raw.splitlines()
    if len(lines) > max_events:
        return ImportResult((), (Diagnostic("event_limit", "", "input exceeds event limit"),))
    for number, line in enumerate(lines, 1):
        if not line.strip():
            diagnostics.append(Diagnostic("blank_line", "", str(number)))
            continue
        try:
            value = json.loads(line, parse_constant=_reject_constant,
                               object_pairs_hook=_unique_object)
            event = Event.from_dict(value)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError,
                KeyError, RecursionError) as error:
            diagnostics.append(Diagnostic("invalid_event", "", f"line {number}: {error}"))
            continue
        previous = seen.get(event.event_id)
        if previous is not None:
            code = "duplicate_id" if previous == event else "duplicate_id_conflict"
            diagnostics.append(Diagnostic(code, event.event_id, f"line {number}"))
            continue
        seen[event.event_id] = event
        events.append(event)
    ledger = CausalLedger(events)
    diagnostics.extend(ledger.validate())
    return ImportResult(tuple(events), tuple(sorted(diagnostics)))


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant {value}")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key {key!r}")
        result[key] = value
    return result
