"""Causally validated trace construction and appends."""

from __future__ import annotations

import hashlib
import threading
from typing import Any

from .model import TraceEvent, TraceSpan
from .sinks import TraceSink


def stable_id(run_id: str, namespace: str, key: str) -> str:
    material = "\0".join((run_id, namespace, key)).encode("utf-8")
    return hashlib.sha256(material).hexdigest()[:32]


class TraceLedger:
    def __init__(self, run_id: str, sink: TraceSink):
        if not run_id:
            raise ValueError("run_id is required")
        self.run_id = run_id
        self.sink = sink
        self._last_timestamp = -1
        self._span_ids: set[str] = set()
        self._event_ids: set[str] = set()
        self._spans: dict[str, TraceSpan] = {}
        self._lock = threading.RLock()
        for record in sink.records():
            if record.run_id != run_id:
                continue
            if isinstance(record, TraceSpan):
                self._span_ids.add(record.span_id)
                self._spans[record.span_id] = record
                timestamp = record.start_ns
            else:
                self._event_ids.add(record.event_id)
                timestamp = record.timestamp_ns
            self._last_timestamp = max(self._last_timestamp, timestamp)

    def _timestamp(self, timestamp_ns: int) -> None:
        if (
            not isinstance(timestamp_ns, int)
            or timestamp_ns < 0
            or timestamp_ns < self._last_timestamp
        ):
            raise ValueError("timestamps must be non-negative and monotonic")
        self._last_timestamp = timestamp_ns

    def add_span(
        self,
        *,
        span_id: str,
        name: str,
        kind: str,
        start_ns: int,
        end_ns: int | None = None,
        parent_span_id: str | None = None,
        links: tuple[str, ...] = (),
        attributes: dict[str, Any] | None = None,
        status: str = "OK",
    ) -> TraceSpan:
        with self._lock:
            self._timestamp(start_ns)
            if span_id in self._span_ids:
                raise ValueError(f"duplicate span identifier {span_id}")
            if parent_span_id is not None:
                parent = self._spans.get(parent_span_id)
                if parent is None:
                    raise ValueError(f"parent span {parent_span_id} must be recorded first")
                if parent.run_id != self.run_id or parent.start_ns > start_ns:
                    raise ValueError("parent span must share the run and start no later than child")
            for link in links:
                if link not in self._spans:
                    raise ValueError(f"causal link target {link} must be recorded first")
            span = TraceSpan(
                span_id,
                self.run_id,
                name,
                kind,
                start_ns,
                end_ns,
                parent_span_id,
                links,
                attributes or {},
                status,
            )
            self.sink.append(span)
            self._span_ids.add(span_id)
            self._spans[span_id] = span
            return span

    def add_event(
        self,
        *,
        event_id: str,
        span_id: str,
        timestamp_ns: int,
        kind: str,
        attributes: dict[str, Any] | None = None,
    ) -> TraceEvent:
        with self._lock:
            self._timestamp(timestamp_ns)
            if event_id in self._event_ids:
                raise ValueError(f"duplicate event identifier {event_id}")
            if span_id not in self._spans:
                raise ValueError(f"event span {span_id} must be recorded first")
            event = TraceEvent(event_id, self.run_id, span_id, timestamp_ns, kind, attributes or {})
            self.sink.append(event)
            self._event_ids.add(event_id)
            return event
