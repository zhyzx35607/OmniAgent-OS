"""Append-only JSONL journal with torn-tail repair and replay validation."""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import RLock
from typing import Any

from .model import MAX_RESULT_BYTES, Invocation, InvocationState, JournalEvent, validate_transition

MAX_RECORD_BYTES = 1_048_576


class JsonlJournal:
    def __init__(self, path: str | Path, *, sync: bool = True) -> None:
        self.path = Path(path)
        self.sync = sync
        self._lock = RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._recover_tail()
        self._states = self.replay()

    def _recover_tail(self) -> None:
        if not self.path.exists():
            self.path.touch()
            return
        data = self.path.read_bytes()
        if not data or data.endswith(b"\n"):
            return
        last_newline = data.rfind(b"\n")
        tail = data[last_newline + 1 :]
        try:
            JournalEvent.decode(tail.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            with self.path.open("r+b") as stream:
                stream.truncate(last_newline + 1)
                stream.flush()
                if self.sync:
                    os.fsync(stream.fileno())
        else:
            with self.path.open("ab") as stream:
                stream.write(b"\n")
                stream.flush()
                if self.sync:
                    os.fsync(stream.fileno())

    def append(self, event: JournalEvent) -> None:
        encoded = event.encode().encode("utf-8")
        if len(encoded) > MAX_RECORD_BYTES:
            raise ValueError("journal record exceeds size limit")
        with self._lock:
            current = self._states.get(event.invocation_id)
            updated = validate_transition(current, event)
            for existing in self._states.values():
                if existing.idempotency_key == event.idempotency_key:
                    if (
                        existing.tool != event.tool
                        or existing.payload_digest != event.payload_digest
                        or existing.invocation_id != event.invocation_id
                    ):
                        raise ValueError("idempotency key reused for a different invocation")
            with self.path.open("ab") as stream:
                stream.write(encoded + b"\n")
                stream.flush()
                if self.sync:
                    os.fsync(stream.fileno())
            self._states[event.invocation_id] = updated

    def replay(self) -> dict[str, Invocation]:
        states: dict[str, Invocation] = {}
        keys: dict[str, str] = {}
        with self.path.open("rb") as stream:
            for number, raw in enumerate(stream, 1):
                if len(raw) > MAX_RECORD_BYTES + 1:
                    raise ValueError(f"journal record {number} exceeds size limit")
                try:
                    event = JournalEvent.decode(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                    raise ValueError(f"invalid journal record {number}: {exc}") from exc
                key_owner = keys.setdefault(event.idempotency_key, event.invocation_id)
                if key_owner != event.invocation_id:
                    raise ValueError(f"duplicate idempotency key at record {number}")
                states[event.invocation_id] = validate_transition(
                    states.get(event.invocation_id), event
                )
        return states

    def states(self) -> dict[str, Invocation]:
        with self._lock:
            return dict(self._states)

    def recover(self, timestamp: str) -> list[Invocation]:
        """Mark durable dispatch intents without terminal outcomes as uncertain."""
        recovered = []
        for invocation in self.states().values():
            if invocation.state == InvocationState.DISPATCHING:
                event = JournalEvent(
                    invocation.invocation_id,
                    invocation.idempotency_key,
                    invocation.tool,
                    invocation.payload_digest,
                    InvocationState.UNCERTAIN,
                    timestamp,
                    payload=invocation.payload,
                )
                self.append(event)
                recovered.append(self._states[invocation.invocation_id])
        return recovered

    def recovery_plan(self, *, redact_payloads: bool = True) -> list[dict[str, Any]]:
        plan = []
        for invocation in sorted(self.states().values(), key=lambda item: item.invocation_id):
            action = (
                "return_result"
                if invocation.state == InvocationState.SUCCEEDED
                else (
                    "safe_to_dispatch"
                    if invocation.state == InvocationState.INTENDED
                    else "manual_resolution"
                    if invocation.state == InvocationState.UNCERTAIN
                    else "do_not_dispatch"
                )
            )
            plan.append(
                {
                    "invocation_id": invocation.invocation_id,
                    "idempotency_key": invocation.idempotency_key,
                    "tool": invocation.tool,
                    "payload_digest": invocation.payload_digest,
                    "state": invocation.state.value,
                    "action": action,
                    "result": (
                        _bounded(invocation.result)
                        if invocation.state == InvocationState.SUCCEEDED
                        else None
                    ),
                    "payload": None if redact_payloads else _bounded(invocation.payload),
                    "error": _safe_error(invocation.error),
                }
            )
        return plan


def _bounded(value: Any) -> Any:
    if value is None:
        return None
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    if len(encoded.encode("utf-8")) <= MAX_RESULT_BYTES:
        return value
    return {
        "truncated": True,
        "sha256": __import__("hashlib").sha256(encoded.encode("utf-8")).hexdigest(),
        "bytes": len(encoded.encode("utf-8")),
    }


def _safe_error(value: str | None) -> str | None:
    if value is None:
        return None
    return value[:512]
