"""Input and query types for trace querying."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class TraceRecord:
    event_id: str
    run_id: str
    agent_id: str
    timestamp: float
    parent_id: str | None = None
    end_time: float | None = None
    tool: str | None = None
    outcome: str = "unknown"

    def __post_init__(self) -> None:
        for name in ("event_id", "run_id", "agent_id", "outcome"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if self.parent_id is not None and (
            not isinstance(self.parent_id, str) or not self.parent_id
        ):
            raise ValueError("parent_id must be a non-empty string or null")
        if self.tool is not None and (not isinstance(self.tool, str) or not self.tool):
            raise ValueError("tool must be a non-empty string or null")
        for name, value in (("timestamp", self.timestamp), ("end_time", self.end_time)):
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
            ):
                raise ValueError(f"{name} must be finite and non-negative")
        if self.end_time is not None and self.end_time < self.timestamp:
            raise ValueError("end_time precedes timestamp")

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> TraceRecord:
        required = {"event_id", "run_id", "agent_id", "timestamp"}
        allowed = required | {"parent_id", "end_time", "tool", "outcome"}
        if not required <= value.keys() or value.keys() - allowed:
            raise ValueError("trace record has missing or unknown fields")
        return cls(**value)

    def as_dict(self) -> dict[str, Any]:
        return {"event_id": self.event_id, "run_id": self.run_id, "agent_id": self.agent_id,
                "timestamp": self.timestamp, "parent_id": self.parent_id,
                "end_time": self.end_time, "tool": self.tool, "outcome": self.outcome}


@dataclass(frozen=True, slots=True)
class Query:
    start_time: float | None = None
    end_time: float | None = None
    agents: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    outcomes: tuple[str, ...] = ()
    limit: int = 1000

    def __post_init__(self) -> None:
        if self.start_time is not None and not math.isfinite(self.start_time):
            raise ValueError("start_time must be finite")
        if self.end_time is not None and not math.isfinite(self.end_time):
            raise ValueError("end_time must be finite")
        if (
            self.start_time is not None
            and self.end_time is not None
            and self.start_time > self.end_time
        ):
            raise ValueError("start_time exceeds end_time")
        if (
            isinstance(self.limit, bool)
            or not isinstance(self.limit, int)
            or not 1 <= self.limit <= 100_000
        ):
            raise ValueError("limit must be between 1 and 100000")
