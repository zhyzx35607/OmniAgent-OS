"""Validated records used by the deterministic lease scheduler."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


def _text(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _time(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")


class TaskStatus(StrEnum):
    PENDING = "pending"
    LEASED = "leased"
    COMPLETED = "completed"


@dataclass(frozen=True)
class Task:
    task_id: str
    payload: dict[str, Any]
    created_at: float
    status: TaskStatus = TaskStatus.PENDING
    attempts: int = 0

    def __post_init__(self) -> None:
        _text(self.task_id, "task_id")
        if not isinstance(self.payload, dict):
            raise ValueError("payload must be an object")
        _time(self.created_at, "created_at")
        if not isinstance(self.status, TaskStatus):
            raise ValueError("invalid task status")
        if (
            isinstance(self.attempts, bool)
            or not isinstance(self.attempts, int)
            or self.attempts < 0
        ):
            raise ValueError("attempts must be a non-negative integer")


@dataclass(frozen=True)
class Worker:
    worker_id: str
    last_seen: float
    claims: int = 0

    def __post_init__(self) -> None:
        _text(self.worker_id, "worker_id")
        _time(self.last_seen, "last_seen")
        if isinstance(self.claims, bool) or not isinstance(self.claims, int) or self.claims < 0:
            raise ValueError("claims must be a non-negative integer")


@dataclass(frozen=True)
class FencingToken:
    task_id: str
    value: int

    def __post_init__(self) -> None:
        _text(self.task_id, "task_id")
        if isinstance(self.value, bool) or not isinstance(self.value, int) or self.value < 1:
            raise ValueError("fencing token must be a positive integer")


@dataclass(frozen=True)
class Lease:
    task_id: str
    worker_id: str
    token: FencingToken
    acquired_at: float
    expires_at: float

    def __post_init__(self) -> None:
        _text(self.task_id, "task_id")
        _text(self.worker_id, "worker_id")
        if not isinstance(self.token, FencingToken) or self.token.task_id != self.task_id:
            raise ValueError("lease token must identify its task")
        _time(self.acquired_at, "acquired_at")
        _time(self.expires_at, "expires_at")
        if self.expires_at <= self.acquired_at:
            raise ValueError("lease expiry must follow acquisition")
