"""Bounded, versioned wire envelopes for remote execution."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

PROTOCOL_VERSION = 1
MAX_ENVELOPE_BYTES = 1_048_576
MAX_PAYLOAD_BYTES = 262_144
MAX_CAPABILITIES = 64


def _canonical(value: Any) -> str:
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("value must be finite JSON data") from error
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValueError("payload exceeds maximum encoded size")
    return encoded


def _text(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _payload(value: dict[str, Any]) -> None:
    if not isinstance(value, dict):
        raise ValueError("payload must be an object")
    _canonical(value)


@dataclass(frozen=True)
class TaskEnvelope:
    run_id: str
    task_id: str
    attempt: int
    required_capabilities: tuple[str, ...]
    payload: dict[str, Any]
    version: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        _text(self.run_id, "run_id")
        _text(self.task_id, "task_id")
        if self.version != PROTOCOL_VERSION:
            raise ValueError("unsupported task protocol version")
        if isinstance(self.attempt, bool) or not isinstance(self.attempt, int) or self.attempt < 1:
            raise ValueError("attempt must be a positive integer")
        if not isinstance(self.required_capabilities, (tuple, list)):
            raise ValueError("required_capabilities must be a sequence")
        if len(self.required_capabilities) > MAX_CAPABILITIES:
            raise ValueError("too many required capabilities")
        for capability in self.required_capabilities:
            _text(capability, "capability")
        _payload(self.payload)

    def encode(self) -> str:
        return _encode(asdict(self))

    @classmethod
    def decode(cls, encoded: str) -> TaskEnvelope:
        value = _decode(
            encoded,
            {"run_id", "task_id", "attempt", "required_capabilities", "payload", "version"},
        )
        value["required_capabilities"] = tuple(value["required_capabilities"])
        return cls(**value)


@dataclass(frozen=True)
class ResultEnvelope:
    run_id: str
    task_id: str
    attempt: int
    worker_id: str
    result: Any
    version: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        _text(self.run_id, "run_id")
        _text(self.task_id, "task_id")
        _text(self.worker_id, "worker_id")
        if self.version != PROTOCOL_VERSION:
            raise ValueError("unsupported result protocol version")
        if isinstance(self.attempt, bool) or not isinstance(self.attempt, int) or self.attempt < 1:
            raise ValueError("attempt must be a positive integer")
        _canonical(self.result)

    def encode(self) -> str:
        return _encode(asdict(self))

    @classmethod
    def decode(cls, encoded: str) -> ResultEnvelope:
        return cls(
            **_decode(encoded, {"run_id", "task_id", "attempt", "worker_id", "result", "version"})
        )


def _encode(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(encoded.encode("utf-8")) > MAX_ENVELOPE_BYTES:
        raise ValueError("envelope exceeds maximum encoded size")
    return encoded


def _decode(encoded: str, fields: set[str]) -> dict[str, Any]:
    if not isinstance(encoded, str):
        raise ValueError("invalid or oversized envelope")
    if len(encoded.encode("utf-8")) > MAX_ENVELOPE_BYTES:
        raise ValueError("invalid or oversized envelope")
    try:
        value = json.loads(encoded)
    except (json.JSONDecodeError, UnicodeError) as error:
        raise ValueError("invalid envelope JSON") from error
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("invalid envelope fields")
    if not isinstance(value.get("version"), int) or isinstance(value.get("version"), bool):
        raise ValueError("invalid envelope version")
    return value
