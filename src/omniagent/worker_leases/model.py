"""Typed public worker lease records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Lease:
    task_id: str
    worker_id: str
    fence: int
    acquired_at: float
    expires_at: float
    run_id: str | None = None

    @property
    def state(self) -> str:
        """A lease record is active while represented by this value."""
        return "active"


@dataclass(frozen=True, slots=True)
class Task:
    task_id: str
    payload: dict[str, Any]
    submitted_at: float
    run_id: str


@dataclass(frozen=True, slots=True)
class Completion:
    task_id: str
    worker_id: str
    fence: int
    result: Any
    completed_at: float
    run_id: str


def valid_id(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def json_value(value: Any) -> Any:
    import json

    try:
        return json.loads(json.dumps(value, allow_nan=False, sort_keys=True))
    except (TypeError, ValueError) as error:
        raise ValueError("value must be finite JSON data") from error
