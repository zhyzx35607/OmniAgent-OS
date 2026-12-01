"""Versioned messages exchanged by distributed task workers."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

PROTOCOL_VERSION = 1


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
        if value["kind"] not in {"register", "claim", "assignment", "heartbeat", "renew",
                                 "result", "complete"}:
            raise ValueError("unsupported protocol message kind")
        if not value["task_id"] or not value["idempotency_key"]:
            raise ValueError("task_id and idempotency_key are required")
        return cls(**value)


def message(kind: str, task_id: str, key: str, worker_id: str | None, **payload: Any) -> Message:
    return Message(PROTOCOL_VERSION, kind, task_id, key, worker_id, payload)
