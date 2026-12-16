"""Append-only JSONL and SQLite event ledger."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

_STORAGE_SENSITIVE_FIELD = re.compile(
    r"prompt|request|payload|body|api.?key|token(?!s(?:$|[_-]|count)|_?count)|"
    r"authorization|secret|password",
    re.I,
)
_STORAGE_SECRET_ASSIGNMENT = re.compile(
    r"((?:[\"']?)(?:api[_ -]?key|access[_ -]?token|authorization|secret|password|token)"
    r"[\"']?\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
    re.I,
)
_STORAGE_BEARER_SECRET = re.compile(r"\bBearer\s+[^\s,;]+", re.I)
_STORAGE_API_KEY = re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{4,}\b", re.I)
_STORAGE_EMAIL = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
_REDACTED = "[已脱敏]"


def redact_for_storage(value: Any) -> Any:
    """Return a recursively copied value with sensitive data redacted."""
    if isinstance(value, dict):
        return {
            key: _REDACTED if isinstance(key, str) and _STORAGE_SENSITIVE_FIELD.search(key)
            else redact_for_storage(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_for_storage(item) for item in value]
    if isinstance(value, str):
        value = _STORAGE_SECRET_ASSIGNMENT.sub(r"\1" + _REDACTED, value)
        value = _STORAGE_BEARER_SECRET.sub(_REDACTED, value)
        value = _STORAGE_API_KEY.sub(_REDACTED, value)
        return _STORAGE_EMAIL.sub(_REDACTED, value)
    return value


@dataclass(frozen=True)
class Event:
    sequence: int
    run_id: str
    kind: str
    timestamp: float
    payload: dict[str, Any]


@dataclass(frozen=True)
class SpanContext:
    trace_id: str
    span_id: str
    parent_span_id: str | None = None


@dataclass(frozen=True)
class Span:
    context: SpanContext
    name: str
    start_time: float
    end_time: float
    status: str = "OK"
    attributes: dict[str, Any] | None = None
    links: tuple[SpanContext, ...] = ()


def _identifier(*parts: str, size: int) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:size]


def span_context(
    run_id: str, boundary: str, key: str, parent: SpanContext | None = None
) -> SpanContext:
    """Create stable context IDs for a boundary and its causal parent."""
    trace_id = parent.trace_id if parent else _identifier(run_id, size=32)
    return SpanContext(trace_id, _identifier(run_id, boundary, key, size=16),
                       parent.span_id if parent else None)


def retry_context(run_id: str, attempt: int, previous: SpanContext,
                  parent: SpanContext | None = None) -> SpanContext:
    """Create a retry span linked to the preceding attempt."""
    return SpanContext(
        span_context(run_id, "retry", str(attempt), parent).trace_id,
        _identifier(run_id, "retry", str(attempt), size=16),
        parent.span_id if parent else None,
    )


def retry_span(
    run_id: str,
    attempt: int,
    previous: SpanContext,
    start_time: float,
    end_time: float,
    parent: SpanContext | None = None,
    status: str = "OK",
) -> Span:
    """Build a retry span causally parented and linked to its previous attempt."""
    return Span(
        retry_context(run_id, attempt, previous, parent),
        "agent.retry",
        start_time,
        end_time,
        status,
        links=(previous,),
    )


class PrivacyFilter:
    """Allow safe span fields and redact sensitive names and configured values."""

    _sensitive = re.compile(
        r"prompt|payload|argument|credential|secret|token|password|authorization|api.?key", re.I
    )

    def __init__(self, sensitive_fields: Iterable[str] = ()):
        self.sensitive_fields = {field.lower() for field in sensitive_fields}
        self.redactions = 0

    def attributes(self, attributes: dict[str, Any] | None) -> dict[str, Any]:
        safe: dict[str, Any] = {}
        for key, value in (attributes or {}).items():
            if self._sensitive.search(key) or key.lower() in self.sensitive_fields:
                self.redactions += 1
                continue
            if isinstance(value, (str, bool, int, float)):
                safe[key] = value
        return safe


class OTLPExporter:
    """Bounded asynchronous OTLP/HTTP JSON exporter with explicit flushing."""

    def __init__(self, endpoint: str, batch_size: int = 64, queue_size: int = 1024,
                 timeout: float = 5.0, sensitive_fields: Iterable[str] = ()):
        if batch_size < 1 or queue_size < 1:
            raise ValueError("batch_size and queue_size must be positive")
        self.endpoint = endpoint
        self.batch_size = batch_size
        self.queue: deque[Span] = deque(maxlen=queue_size)
        self.dropped = 0
        self.failures = 0
        self.exported = 0
        self.attempted = 0
        self.timeout = timeout
        self.filter = PrivacyFilter(sensitive_fields)
        self._condition = threading.Condition()
        self._closed = False
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def export(self, spans: Iterable[Span]) -> None:
        with self._condition:
            if self._closed:
                raise RuntimeError("exporter is shut down")
            for span in spans:
                self.attempted += 1
                if len(self.queue) == self.queue.maxlen:
                    self.queue.popleft()
                    self.dropped += 1
                self.queue.append(span)
            self._condition.notify_all()

    def _worker(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self.queue or self._closed)
                if not self.queue and self._closed:
                    return
                batch = [self.queue.popleft() for _ in range(min(self.batch_size, len(self.queue)))]
            self._send(batch)

    def _send(self, spans: list[Span]) -> None:
        records = []
        for span in spans:
            attrs = self.filter.attributes(span.attributes)
            records.append({
                "traceId": span.context.trace_id, "spanId": span.context.span_id,
                "parentSpanId": span.context.parent_span_id or "", "name": span.name,
                "kind": 1, "startTimeUnixNano": str(int(span.start_time * 1e9)),
                "endTimeUnixNano": str(int(span.end_time * 1e9)),
                "attributes": [
                    {"key": key, "value": self._otlp_value(value)}
                    for key, value in attrs.items()
                ],
                "status": {
                    "code": 1 if span.status == "OK" else 2,
                    "message": "" if span.status == "OK" else span.status,
                },
                "links": [
                    {"traceId": link.trace_id, "spanId": link.span_id} for link in span.links
                ],
            })
        body = {"resourceSpans": [{"scopeSpans": [{"spans": records}]}]}
        request = urllib.request.Request(self.endpoint, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                response.read()
                if response.status >= 300:
                    self.failures += len(spans)
                else:
                    self.exported += len(spans)
        except (OSError, urllib.error.URLError):
            self.failures += len(spans)

    @staticmethod
    def _otlp_value(value: Any) -> dict[str, Any]:
        if isinstance(value, bool):
            key = "boolValue"
        elif isinstance(value, int):
            key = "intValue"
        elif isinstance(value, float):
            key = "doubleValue"
        else:
            key = "stringValue"
        return {key: str(value) if key in ("intValue", "doubleValue") else value}

    def shutdown(self) -> dict[str, int]:
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        self._thread.join()
        return {"attempted_spans": self.attempted, "exported_spans": self.exported,
                "dropped_spans": self.dropped, "redactions": self.filter.redactions,
                "export_failures": self.failures}


class EventLedger:
    def __init__(self, sqlite_path: str | Path, jsonl_path: str | Path | None = None):
        self.sqlite_path = Path(sqlite_path)
        self.jsonl_path = Path(jsonl_path) if jsonl_path else None
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        if self.jsonl_path:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS events ("
                "sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL, kind TEXT NOT NULL, "
                "timestamp REAL NOT NULL, payload TEXT NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.sqlite_path)

    def append(self, run_id: str, kind: str, timestamp: float, payload: dict[str, Any]) -> Event:
        with self._connect() as db:
            row = db.execute("SELECT COALESCE(MAX(sequence), 0) + 1 FROM events").fetchone()
            event = Event(row[0], run_id, kind, timestamp, payload)
            stored_payload = redact_for_storage(payload)
            encoded = json.dumps(stored_payload, sort_keys=True, separators=(",", ":"))
            db.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?)",
                (event.sequence, run_id, kind, timestamp, encoded),
            )
        if self.jsonl_path:
            stored_event = asdict(event)
            stored_event["payload"] = stored_payload
            with self.jsonl_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(stored_event, sort_keys=True) + "\n")
        return event

    def events(self, run_id: str | None = None) -> list[Event]:
        with self._connect() as db:
            if run_id is None:
                rows = db.execute(
                    "SELECT sequence, run_id, kind, timestamp, payload FROM events "
                    "ORDER BY sequence"
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT sequence, run_id, kind, timestamp, payload FROM events "
                    "WHERE run_id=? ORDER BY sequence",
                    (run_id,),
                ).fetchall()
        return [
            Event(seq, run, kind, stamp, json.loads(payload))
            for seq, run, kind, stamp, payload in rows
        ]

    def diff(self, left: str, right: str) -> list[dict[str, Any]]:
        a, b = self.events(left), self.events(right)
        return [
            {
                "index": i,
                "left": asdict(a[i]) if i < len(a) else None,
                "right": asdict(b[i]) if i < len(b) else None,
            }
            for i in range(max(len(a), len(b)))
            if i >= len(a) or i >= len(b) or a[i] != b[i]
        ]
