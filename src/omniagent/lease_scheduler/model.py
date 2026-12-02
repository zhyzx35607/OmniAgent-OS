"""Typed immutable lease scheduler records."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class LeaseState(StrEnum):
    PENDING = "pending"
    LEASED = "leased"
    COMPLETED = "completed"


@dataclass(frozen=True)
class Task:
    task_id: str
    payload: Any


@dataclass(frozen=True)
class Lease:
    task_id: str
    worker_id: str
    fencing_token: int
    expires_at: float


@dataclass(frozen=True)
class Completion:
    task_id: str
    worker_id: str
    fencing_token: int
    result: Any
    completed_at: float


def validate_duration(duration: float, maximum: float) -> None:
    if (
        isinstance(duration, bool)
        or not isinstance(duration, (int, float))
        or not math.isfinite(duration)
    ):
        raise ValueError("lease duration must be a finite number")
    if duration <= 0 or duration > maximum:
        raise ValueError(f"lease duration must be in (0, {maximum}]")
