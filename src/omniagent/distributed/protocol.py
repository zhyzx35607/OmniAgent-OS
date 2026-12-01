"""Versioned messages exchanged by distributed task workers."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

PROTOCOL_VERSION = 1


def bounded_remaining_timeout_seconds(
    remaining_seconds: float, *, overhead_seconds: float = 0
) -> float:
    """Reserve transport time and return a finite, non-negative wire duration."""
    for value, name in (
        (remaining_seconds, "remaining_seconds"),
        (overhead_seconds, "overhead_seconds"),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError(f"{name} must be a finite number")
    if remaining_seconds < 0 or overhead_seconds < 0:
        raise ValueError("deadline durations must be non-negative")
    return max(0.0, float(remaining_seconds) - float(overhead_seconds))


@dataclass(frozen=True)
class Message:
    version: int
    kind: str
    task_id: str
    idempotency_key: str
    worker_id: str | None
    payload: dict[str, Any]

    def encode(self) -> str:
        return json.dumps(self.__dict__, sort_keys=True, separators=(",", ":"))

    @classmethod
    def decode(cls, encoded: str) -> Message:
        value = json.loads(encoded)
        required = {"version", "kind", "task_id", "idempotency_key", "worker_id", "payload"}
        if set(value) != required:
            raise ValueError("invalid protocol message fields")
        if value["version"] != PROTOCOL_VERSION:
            raise ValueError(f"unsupported protocol version: {value['version']}")
        if not isinstance(value["payload"], dict):
            raise ValueError("message payload must be an object")
        if "remaining_timeout_seconds" in value["payload"]:
            bounded_remaining_timeout_seconds(value["payload"]["remaining_timeout_seconds"])
        if value["kind"] not in {
            "register",
            "claim",
            "assignment",
            "heartbeat",
            "renew",
            "result",
            "complete",
        }:
            raise ValueError("unsupported protocol message kind")
        if not value["task_id"] or not value["idempotency_key"]:
            raise ValueError("task_id and idempotency_key are required")
        return cls(**value)


def message(kind: str, task_id: str, key: str, worker_id: str | None, **payload: Any) -> Message:
    return Message(PROTOCOL_VERSION, kind, task_id, key, worker_id, payload)
