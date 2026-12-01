"""Versioned execution records exchanged by coordinators and workers."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any, ClassVar

MODEL_VERSION = 1


class VersionedModel:
    VERSION: ClassVar[int] = MODEL_VERSION

    def encode(self) -> str:
        value = asdict(self)  # type: ignore[arg-type]
        value["version"] = self.VERSION
        return json.dumps(value, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class Task(VersionedModel):
    task_id: str
    payload: dict[str, Any]
    idempotency_key: str
    status: str = "pending"
    attempts: int = 0
    fence: int = 0

    @classmethod
    def decode(cls, encoded: str) -> Task:
        value = _decode(
            encoded,
            {"task_id", "payload", "idempotency_key", "status", "attempts", "fence"},
        )
        return cls(**value)


@dataclass(frozen=True)
class Lease(VersionedModel):
    task_id: str
    worker_id: str
    fence: int
    expires_at: float
    idempotency_key: str

    @classmethod
    def decode(cls, encoded: str) -> Lease:
        return cls(
            **_decode(
                encoded, {"task_id", "worker_id", "fence", "expires_at", "idempotency_key"}
            )
        )


@dataclass(frozen=True)
class WorkerHeartbeat(VersionedModel):
    worker_id: str
    observed_at: float
    metadata: dict[str, Any]

    @classmethod
    def decode(cls, encoded: str) -> WorkerHeartbeat:
        return cls(**_decode(encoded, {"worker_id", "observed_at", "metadata"}))


@dataclass(frozen=True)
class Completion(VersionedModel):
    task_id: str
    idempotency_key: str
    worker_id: str
    fence: int
    result: Any
    committed_at: float

    @classmethod
    def decode(cls, encoded: str) -> Completion:
        return cls(
            **_decode(
                encoded,
                {"task_id", "idempotency_key", "worker_id", "fence", "result", "committed_at"},
            )
        )


def _decode(encoded: str, fields: set[str]) -> dict[str, Any]:
    value = json.loads(encoded)
    if not isinstance(value, dict) or set(value) != fields | {"version"}:
        raise ValueError("invalid versioned model fields")
    if value.pop("version") != MODEL_VERSION:
        raise ValueError("unsupported execution model version")
    return value
