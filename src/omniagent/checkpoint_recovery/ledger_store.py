"""Atomic durable persistence for the causal run ledger."""

from __future__ import annotations

import fcntl
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ..causal_ledger import CausalLedger, Diagnostic, Event, import_jsonl
from ..causal_ledger.ledger import MAX_EVENTS, MAX_INPUT_BYTES


class CausalLedgerStore:
    """Persist a causal ledger as validated, atomically replaced JSONL.

    The adjacent lock file coordinates append operations from independent processes.
    Each append validates the complete candidate history before replacing the durable
    file, so an invalid or interrupted write cannot partially publish an event.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        max_input_bytes: int = MAX_INPUT_BYTES,
        max_events: int = MAX_EVENTS,
    ) -> None:
        if type(max_input_bytes) is not int or max_input_bytes < 1:
            raise ValueError("max_input_bytes must be positive")
        if type(max_events) is not int or max_events < 1:
            raise ValueError("max_events must be positive")
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.max_input_bytes = max_input_bytes
        self.max_events = max_events

    def load(self) -> CausalLedger:
        """Read and validate the complete persisted ledger."""
        if not self.path.exists():
            return CausalLedger()
        if self.path.stat().st_size > self.max_input_bytes:
            raise ValueError("input_limit:ledger exceeds configured byte limit")
        raw = self.path.read_bytes()
        imported = import_jsonl(
            raw,
            max_input_bytes=self.max_input_bytes,
            max_events=self.max_events,
        )
        if imported.diagnostics:
            raise ValueError(_diagnostic_message(imported.diagnostics))
        return CausalLedger(imported.events)

    def append(self, event: Event) -> bool:
        """Validate and atomically append an event, returning false for an identical ID."""
        if not isinstance(event, Event):
            raise TypeError("ledger store accepts Event instances")
        with self._exclusive_lock():
            ledger = self.load()
            events = ledger.events()
            if len(events) >= self.max_events and event.event_id not in {
                current.event_id for current in events
            }:
                raise ValueError("event_limit:ledger exceeds configured event limit")
            added = ledger.append(event)
            if not added:
                return False
            diagnostics = ledger.validate()
            if diagnostics:
                raise ValueError(_diagnostic_message(diagnostics))
            payload = ledger.export_jsonl()
            if len(payload) > self.max_input_bytes:
                raise ValueError("input_limit:ledger exceeds configured byte limit")
            self._replace(payload)
            return True

    @contextmanager
    def _exclusive_lock(self) -> Iterator[None]:
        descriptor = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def _replace(self, payload: bytes) -> None:
        descriptor, temporary_name = tempfile.mkstemp(
            dir=self.path.parent, prefix=f".{self.path.name}."
        )
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, self.path)
            directory_descriptor = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)


def _diagnostic_message(diagnostics: tuple[Diagnostic, ...]) -> str:
    return "invalid causal ledger: " + "; ".join(
        f"{item.code}:{item.event_id}:{item.detail}" for item in sorted(diagnostics)
    )
