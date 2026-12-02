"""Typed task and lease records."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


def _valid_text(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _valid_time(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")


@dataclass(frozen=True)
class Task:
    task_id: str
    payload: dict[str, Any]
    created_at: float

    def __post_init__(self) -> None:
        _valid_text(self.task_id, "task_id")
        if not isinstance(self.payload, dict):
            raise ValueError("payload must be an object")
        _valid_time(self.created_at, "created_at")


@dataclass(frozen=True)
class Lease:
    task_id: str
    worker_id: str
    fence: int
    acquired_at: float
    expires_at: float

    def __post_init__(self) -> None:
        _valid_text(self.task_id, "task_id")
        _valid_text(self.worker_id, "worker_id")
        if isinstance(self.fence, bool) or not isinstance(self.fence, int) or self.fence < 1:
            raise ValueError("fence must be a positive integer")
        _valid_time(self.acquired_at, "acquired_at")
        _valid_time(self.expires_at, "expires_at")
        if self.expires_at <= self.acquired_at:
            raise ValueError("lease expiry must follow acquisition")
