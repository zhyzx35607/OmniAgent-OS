"""Validated segment envelopes for distributed trace reconstruction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

ENVELOPE_VERSION = 1
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{label} must be 1-128 safe identifier characters")
    return value


@dataclass(frozen=True)
class TraceSegment:
    run_id: str
    worker_id: str
    sequence: int
    events: tuple[dict[str, Any], ...]
    schema_version: int = ENVELOPE_VERSION

    def __post_init__(self) -> None:
        _identifier(self.run_id, "run_id")
        _identifier(self.worker_id, "worker_id")
        if type(self.sequence) is not int or self.sequence < 0:
            raise ValueError("sequence must be a non-negative integer")
        if self.schema_version != ENVELOPE_VERSION:
            raise ValueError(f"unsupported segment schema version {self.schema_version}")
        if not isinstance(self.events, (list, tuple)):
            raise ValueError("events must be an array")
        seen: set[str] = set()
        for event in self.events:
            if not isinstance(event, dict):
                raise ValueError("events must contain objects")
            _identifier(event.get("event_id"), "event_id")
            _identifier(event.get("span_id"), "span_id")
            parent = event.get("parent_span_id")
            if parent is not None:
                _identifier(parent, "parent_span_id")
            if type(event.get("timestamp_ns")) is not int or event["timestamp_ns"] < 0:
                raise ValueError("timestamp_ns must be a non-negative integer")
            if event["event_id"] in seen:
                raise ValueError("event_id must be unique within a segment")
            seen.add(event["event_id"])
        object.__setattr__(self, "events", tuple(dict(event) for event in self.events))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TraceSegment:
        if not isinstance(data, dict):
            raise ValueError("segment must be a JSON object")
        return cls(
            run_id=data.get("run_id"),
            worker_id=data.get("worker_id"),
            sequence=data.get("sequence"),
            events=data.get("events"),
            schema_version=data.get("schema_version"),
        )
