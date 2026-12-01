"""Append-only trace sinks with explicit bounded-capacity policies."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Protocol

from .model import TraceEvent, TraceSpan, record_to_dict

Record = TraceEvent | TraceSpan


class TraceSink(Protocol):
    def append(self, record: Record) -> bool: ...

    def records(self) -> tuple[Record, ...]: ...


class _BoundedSink:
    def __init__(
        self, max_events: int = 100_000, max_bytes: int = 64 * 1024 * 1024, overflow: str = "raise"
    ):
        if max_events < 1 or max_bytes < 1:
            raise ValueError("max_events and max_bytes must be positive")
        if overflow not in {"raise", "drop_newest"}:
            raise ValueError("overflow must be 'raise' or 'drop_newest'")
        self.max_events = max_events
        self.max_bytes = max_bytes
        self.overflow = overflow
        self.dropped = 0
        self._records: list[Record] = []
        self._encoded: list[bytes] = []
        self._bytes = 0
        self._lock = threading.Lock()

    def _serialize(self, record: Record) -> bytes:
        return (
            json.dumps(
                record_to_dict(record),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")

    def _check_capacity(self, encoded: bytes) -> bool:
        if len(self._records) < self.max_events and self._bytes + len(encoded) <= self.max_bytes:
            return True
        if self.overflow == "drop_newest":
            self.dropped += 1
            return False
        raise OverflowError("trace sink capacity exceeded")

    def records(self) -> tuple[Record, ...]:
        with self._lock:
            return tuple(self._records)


class InMemoryTraceSink(_BoundedSink):
    def append(self, record: Record) -> bool:
        encoded = self._serialize(record)
        with self._lock:
            if not self._check_capacity(encoded):
                return False
            self._records.append(record)
            self._encoded.append(encoded)
            self._bytes += len(encoded)
            return True


class JsonlTraceSink(_BoundedSink):
    """Append records to JSONL. New files are created exclusively to prevent accidental rewrite."""

    def __init__(
        self,
        path: str | Path,
        max_events: int = 100_000,
        max_bytes: int = 64 * 1024 * 1024,
        overflow: str = "raise",
    ):
        super().__init__(max_events, max_bytes, overflow)
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)
        existing = self.path.read_bytes()
        if existing:
            from .reconstruct import load_jsonl

            records, diagnostics = load_jsonl(self.path)
            if diagnostics:
                raise ValueError("cannot append to malformed trace JSONL")
            if len(existing) > max_bytes or len(records) > max_events:
                raise OverflowError("existing trace exceeds configured sink capacity")
            self._records.extend(records)
            self._encoded = [self._serialize(record) for record in records]
            self._bytes = len(existing)

    def append(self, record: Record) -> bool:
        encoded = self._serialize(record)
        with self._lock:
            if not self._check_capacity(encoded):
                return False
            with self.path.open("ab") as stream:
                stream.write(encoded)
                stream.flush()
            self._records.append(record)
            self._encoded.append(encoded)
            self._bytes += len(encoded)
            return True
