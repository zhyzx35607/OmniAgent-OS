"""Versioned, JSON-compatible events used by deterministic trace replay."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

TRACE_VERSION = 1


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True, slots=True)
class TraceEvent:
    """One immutable trace record with stable run, step, and causal identifiers."""

    run_id: str
    step_id: str
    causal_id: str
    kind: str
    payload: dict[str, Any]
    sequence: int
    version: int = TRACE_VERSION

    def __post_init__(self) -> None:
        for name in ("run_id", "step_id", "causal_id", "kind"):
            if not getattr(self, name) or not isinstance(getattr(self, name), str):
                raise ValueError(f"{name} must be a non-empty string")
        if self.version != TRACE_VERSION:
            raise ValueError(f"unsupported trace version: {self.version}")
        if self.sequence < 0:
            raise ValueError("sequence must be non-negative")
        if not isinstance(self.payload, dict):
            raise ValueError("payload must be an object")

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "sequence": self.sequence,
            "run_id": self.run_id,
            "step_id": self.step_id,
            "causal_id": self.causal_id,
            "kind": self.kind,
            "payload": self.payload,
        }

    def to_json(self) -> str:
        return canonical_json(self.as_dict())

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> TraceEvent:
        required = {"version", "sequence", "run_id", "step_id", "causal_id", "kind", "payload"}
        if set(value) != required:
            raise ValueError(f"trace event fields must be exactly {sorted(required)}")
        return cls(
            run_id=value["run_id"],
            step_id=value["step_id"],
            causal_id=value["causal_id"],
            kind=value["kind"],
            payload=value["payload"],
            sequence=value["sequence"],
            version=value["version"],
        )

    @classmethod
    def from_json(cls, line: str) -> TraceEvent:
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError("trace event must be a JSON object")
        return cls.from_dict(value)


def load_jsonl(
    text: str, *, max_events: int = 100_000, max_line_bytes: int = 1_048_576
) -> list[TraceEvent]:
    events: list[TraceEvent] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if len(line.encode("utf-8")) > max_line_bytes:
            raise ValueError(f"line {line_number} exceeds {max_line_bytes} bytes")
        if len(events) >= max_events:
            raise ValueError(f"trace exceeds {max_events} events")
        event = TraceEvent.from_json(line)
        if event.sequence != len(events):
            raise ValueError(
                f"line {line_number}: expected sequence {len(events)}, got {event.sequence}"
            )
        if events and event.run_id != events[0].run_id:
            raise ValueError(f"line {line_number}: run_id differs from trace")
        events.append(event)
    return events


def dump_jsonl(events: list[TraceEvent]) -> str:
    return "".join(event.to_json() + "\n" for event in events)
