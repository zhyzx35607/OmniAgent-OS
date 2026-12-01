"""Versioned journal events and deterministic invocation state."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

VERSION = 1
MAX_RESULT_BYTES = 16_384
_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class InvocationState(StrEnum):
    INTENDED = "intended"
    DISPATCHING = "dispatching"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNCERTAIN = "uncertain"
    RETRYING = "retrying"


_TRANSITIONS = {
    None: {InvocationState.INTENDED},
    InvocationState.INTENDED: {InvocationState.DISPATCHING, InvocationState.CANCELLED},
    InvocationState.DISPATCHING: {
        InvocationState.SUCCEEDED,
        InvocationState.FAILED,
        InvocationState.CANCELLED,
        InvocationState.UNCERTAIN,
    },
    InvocationState.UNCERTAIN: {InvocationState.RETRYING},
    InvocationState.RETRYING: {
        InvocationState.DISPATCHING,
        InvocationState.SUCCEEDED,
        InvocationState.FAILED,
        InvocationState.CANCELLED,
        InvocationState.UNCERTAIN,
    },
    InvocationState.SUCCEEDED: set(),
    InvocationState.FAILED: set(),
    InvocationState.CANCELLED: set(),
}


def canonical_json(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def payload_digest(payload: Any) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class JournalEvent:
    invocation_id: str
    idempotency_key: str
    tool: str
    payload_digest: str
    state: InvocationState
    timestamp: str
    payload: Any = None
    result: Any = None
    error: str | None = None
    version: int = VERSION

    def __post_init__(self) -> None:
        if self.version != VERSION:
            raise ValueError(f"unsupported journal event version {self.version}")
        for name, value in (
            ("invocation_id", self.invocation_id),
            ("idempotency_key", self.idempotency_key),
            ("tool", self.tool),
        ):
            if not isinstance(value, str) or not _ID_PATTERN.fullmatch(value):
                raise ValueError(f"invalid {name}")
        if not re.fullmatch(r"[0-9a-f]{64}", self.payload_digest):
            raise ValueError("invalid payload digest")
        if not isinstance(self.timestamp, str) or not self.timestamp:
            raise ValueError("timestamp must be a non-empty string")
        if self.payload is not None and payload_digest(self.payload) != self.payload_digest:
            raise ValueError("payload digest mismatch")
        if self.state == InvocationState.SUCCEEDED:
            if self.result is None:
                raise ValueError("successful event requires a result")
            canonical_json(self.result)
        if self.state == InvocationState.FAILED and not self.error:
            raise ValueError("failed event requires an error")
        if self.error is not None and len(self.error.encode("utf-8")) > 4096:
            raise ValueError("error exceeds journal limit")

    def encode(self) -> str:
        return canonical_json(
            {
                "version": self.version,
                "invocation_id": self.invocation_id,
                "idempotency_key": self.idempotency_key,
                "tool": self.tool,
                "payload_digest": self.payload_digest,
                "state": self.state.value,
                "timestamp": self.timestamp,
                "payload": self.payload,
                "result": self.result,
                "error": self.error,
            }
        )

    @classmethod
    def decode(cls, line: str) -> JournalEvent:
        value = json.loads(line)
        expected = {
            "version",
            "invocation_id",
            "idempotency_key",
            "tool",
            "payload_digest",
            "state",
            "timestamp",
            "payload",
            "result",
            "error",
        }
        if not isinstance(value, dict) or set(value) != expected:
            raise ValueError("invalid journal event fields")
        value["state"] = InvocationState(value["state"])
        return cls(**value)


@dataclass(frozen=True)
class Invocation:
    invocation_id: str
    idempotency_key: str
    tool: str
    payload_digest: str
    state: InvocationState
    result: Any = None
    error: str | None = None
    payload: Any = None


def validate_transition(previous: Invocation | None, event: JournalEvent) -> Invocation:
    state = previous.state if previous else None
    if event.state not in _TRANSITIONS[state]:
        raise ValueError(f"invalid invocation transition {state!s} -> {event.state.value}")
    if previous and (
        previous.invocation_id != event.invocation_id
        or previous.idempotency_key != event.idempotency_key
        or previous.tool != event.tool
        or previous.payload_digest != event.payload_digest
    ):
        raise ValueError("invocation identity changed across journal events")
    return Invocation(
        event.invocation_id,
        event.idempotency_key,
        event.tool,
        event.payload_digest,
        event.state,
        event.result
        if event.state == InvocationState.SUCCEEDED
        else (previous.result if previous else None),
        event.error,
        event.payload if event.payload is not None else (previous.payload if previous else None),
    )
