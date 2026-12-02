"""Typed, versioned records for durable worker leases."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from typing import Any, ClassVar

VERSION = 1


class Record:
    VERSION: ClassVar[int] = VERSION

    def encode(self) -> str:
        value = asdict(self)  # type: ignore[arg-type]
        value["version"] = self.VERSION
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class Task(Record):
    task_id: str
    payload: dict[str, Any]
    submitted_at: float
    run_id: str = "default"

    def __post_init__(self) -> None:
        _text(self.task_id, "task_id")
        _text(self.run_id, "run_id")
        if not isinstance(self.payload, dict):
            raise ValueError("payload must be an object")
        _time(self.submitted_at, "submitted_at")

    @classmethod
    def decode(cls, encoded: str) -> Task:
        return _decode(cls, encoded, {"task_id", "payload", "submitted_at", "run_id"})


@dataclass(frozen=True)
class Lease(Record):
    task_id: str
    worker_id: str
    fence: int
    expires_at: float
    run_id: str = "default"

    def __post_init__(self) -> None:
        _text(self.task_id, "task_id")
        _text(self.worker_id, "worker_id")
        _text(self.run_id, "run_id")
        if isinstance(self.fence, bool) or not isinstance(self.fence, int) or self.fence < 1:
            raise ValueError("fence must be a positive integer")
        _time(self.expires_at, "expires_at")

    @classmethod
    def decode(cls, encoded: str) -> Lease:
        return _decode(cls, encoded, {"task_id", "worker_id", "fence", "expires_at", "run_id"})


@dataclass(frozen=True)
class Completion(Record):
    task_id: str
    worker_id: str
    fence: int
    result: Any
    completed_at: float
    run_id: str = "default"

    def __post_init__(self) -> None:
        _text(self.task_id, "task_id")
        _text(self.worker_id, "worker_id")
        _text(self.run_id, "run_id")
        if isinstance(self.fence, bool) or not isinstance(self.fence, int) or self.fence < 1:
            raise ValueError("fence must be a positive integer")
        _time(self.completed_at, "completed_at")

    @classmethod
    def decode(cls, encoded: str) -> Completion:
        return _decode(
            cls, encoded, {"task_id", "worker_id", "fence", "result", "completed_at", "run_id"}
        )


@dataclass(frozen=True)
class LeaseTransition(Record):
    """Typed audit record for a lease lifecycle transition."""

    task_id: str
    worker_id: str
    fence: int
    transition: str
    at: float

    def __post_init__(self) -> None:
        _text(self.task_id, "task_id")
        _text(self.worker_id, "worker_id")
        if isinstance(self.fence, bool) or not isinstance(self.fence, int) or self.fence < 1:
            raise ValueError("fence must be a positive integer")
        if self.transition not in {"assigned", "renewed", "expired", "revoked", "completed"}:
            raise ValueError("invalid lease transition")
        _time(self.at, "at")

    @classmethod
    def decode(cls, encoded: str) -> LeaseTransition:
        return _decode(cls, encoded, {"task_id", "worker_id", "fence", "transition", "at"})


def _text(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _time(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")


def _decode(cls: type, encoded: str, fields: set[str]):
    value = json.loads(encoded)
    if not isinstance(value, dict) or set(value) != fields | {"version"}:
        raise ValueError("invalid versioned lease record fields")
    if value.pop("version") != VERSION:
        raise ValueError("unsupported lease record version")
    return cls(**value)
