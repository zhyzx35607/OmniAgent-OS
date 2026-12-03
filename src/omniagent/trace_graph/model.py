"""Versioned, JSON-compatible events for durable agent execution traces."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

TRACE_SCHEMA_VERSION = 1
TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled", "timed_out"})
EVENT_TYPES = frozenset(
    {
        "run_started",
        "run_finished",
        "step_started",
        "step_finished",
        "span_started",
        "span_finished",
        "tool_attempt_started",
        "tool_attempt_finished",
    }
)


def canonical_json(value: Any) -> str:
    """Encode JSON deterministically for stable output and hashing."""
    _validate_json_value(value, "value")
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def _validate_json_value(value: Any, path: str) -> None:
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        if not -(2**63) <= value <= 2**64 - 1:
            raise ValueError(f"{path} contains an integer outside the JSON integer range")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} contains a non-finite number")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _validate_json_value(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} contains a non-string object key")
            _validate_json_value(item, f"{path}.{key}")
        return
    raise ValueError(f"{path} contains a value that cannot be encoded as JSON")


def _freeze_json(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json(item) for item in value)
    return value


def _copy_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _copy_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_copy_json(item) for item in value]
    return value


def make_event_id(run_id: str, sequence: int, event_type: str) -> str:
    """Return the stable ID used by both the Python API and Rust store.

    Fields are length-prefixed so IDs cannot collide through concatenation. The integer
    fields use network byte order, matching the on-disk Rust implementation.
    """
    _require_name("run_id", run_id)
    _require_name("event_type", event_type)
    _require_int("sequence", sequence, minimum=0)
    run = run_id.encode("utf-8")
    kind = event_type.encode("utf-8")
    material = len(run).to_bytes(8, "big") + run + sequence.to_bytes(8, "big")
    material += len(kind).to_bytes(8, "big") + kind
    return "evt_" + hashlib.sha256(material).hexdigest()


def _require_name(name: str, value: Any) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _require_int(
    name: str, value: Any, *, minimum: int, maximum: int = 2**64 - 1
) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < minimum
        or value > maximum
    ):
        raise ValueError(f"{name} must be an integer in range {minimum}..{maximum}")


def _require_signed_int(name: str, value: Any) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not -(2**63) <= value <= 2**63 - 1
    ):
        raise ValueError(f"{name} must be a signed 64-bit integer")


@dataclass(frozen=True, slots=True)
class TraceEvent:
    """One immutable trace event with explicit clock, span, and retry context."""

    event_id: str
    run_id: str
    sequence: int
    event_type: str
    wall_time_ns: int
    monotonic_ns: int
    step_id: str | None = None
    span_id: str | None = None
    parent_span_id: str | None = None
    causal_links: tuple[str, ...] = ()
    attempt: int | None = None
    tool_name: str | None = None
    terminal_state: str | None = None
    failure: Mapping[str, Any] | None = None
    schema_version: int = TRACE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _require_name("event_id", self.event_id)
        _require_name("run_id", self.run_id)
        _require_int("sequence", self.sequence, minimum=0)
        _require_name("event_type", self.event_type)
        if self.event_type not in EVENT_TYPES:
            raise ValueError(f"unsupported event_type: {self.event_type}")
        _require_signed_int("wall_time_ns", self.wall_time_ns)
        _require_int("monotonic_ns", self.monotonic_ns, minimum=0)
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != TRACE_SCHEMA_VERSION
        ):
            raise ValueError(f"unsupported schema_version: {self.schema_version}")
        for name in ("step_id", "span_id", "parent_span_id", "tool_name"):
            value = getattr(self, name)
            if value is not None:
                _require_name(name, value)
        if self.attempt is not None:
            _require_int("attempt", self.attempt, minimum=1, maximum=2**32 - 1)
        if self.terminal_state is not None and self.terminal_state not in TERMINAL_STATES:
            raise ValueError(f"unsupported terminal_state: {self.terminal_state}")
        if not isinstance(self.causal_links, tuple) or any(
            not isinstance(link, str) or not link.strip() for link in self.causal_links
        ):
            raise ValueError("causal_links must be a tuple of non-empty event ids")
        if len(set(self.causal_links)) != len(self.causal_links):
            raise ValueError("causal_links must be unique")
        if self.event_id in self.causal_links:
            raise ValueError("an event cannot causally link to itself")
        if self.event_id != make_event_id(self.run_id, self.sequence, self.event_type):
            raise ValueError("event_id does not match the deterministic event ID")
        if self.failure is not None and not isinstance(self.failure, dict):
            raise ValueError("failure must be an object or null")
        if self.failure is not None:
            _validate_json_value(self.failure, "failure")
            object.__setattr__(self, "failure", _freeze_json(self.failure))
        if self.failure is not None and self.terminal_state != "failed":
            raise ValueError("failure provenance is only valid for failed terminal events")
        self._validate_event_fields()

    def _validate_event_fields(self) -> None:
        kind = self.event_type
        needs_step = kind.startswith(("step_", "span_", "tool_attempt_"))
        needs_span = kind.startswith(("span_", "tool_attempt_"))
        if needs_step != (self.step_id is not None):
            raise ValueError(f"{kind} {'requires' if needs_step else 'forbids'} step_id")
        if needs_span != (self.span_id is not None):
            raise ValueError(f"{kind} {'requires' if needs_span else 'forbids'} span_id")
        is_tool = kind.startswith("tool_attempt_")
        if is_tool != (self.attempt is not None and self.tool_name is not None):
            requirement = "requires" if is_tool else "forbids"
            raise ValueError(f"{kind} {requirement} attempt and tool_name")
        if self.parent_span_id is not None and self.span_id is None:
            raise ValueError("parent_span_id requires span_id")
        is_terminal_event = kind.endswith("_finished")
        if is_terminal_event != (self.terminal_state is not None):
            raise ValueError(
                f"{kind} {'requires' if is_terminal_event else 'forbids'} terminal_state"
            )
        if self.terminal_state == "failed":
            if not isinstance(self.failure, Mapping):
                raise ValueError("failed terminal events require failure provenance")
            if not all(
                isinstance(self.failure.get(key), str) and self.failure[key].strip()
                for key in ("source", "message")
            ):
                raise ValueError("failure provenance requires non-empty source and message")

    def as_dict(self) -> dict[str, Any]:
        """Return the complete wire object, retaining null optional fields."""
        return {
            "schema_version": self.schema_version,
            "event_id": self.event_id,
            "run_id": self.run_id,
            "sequence": self.sequence,
            "event_type": self.event_type,
            "step_id": self.step_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "causal_links": list(self.causal_links),
            "wall_time_ns": self.wall_time_ns,
            "monotonic_ns": self.monotonic_ns,
            "attempt": self.attempt,
            "tool_name": self.tool_name,
            "terminal_state": self.terminal_state,
            "failure": _copy_json(self.failure),
        }

    def to_json(self) -> str:
        return canonical_json(self.as_dict())

    @classmethod
    def create(cls, *, run_id: str, sequence: int, event_type: str, **fields: Any) -> TraceEvent:
        """Construct an event while deriving its deterministic ID."""
        return cls(
            event_id=make_event_id(run_id, sequence, event_type),
            run_id=run_id,
            sequence=sequence,
            event_type=event_type,
            **fields,
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> TraceEvent:
        if not isinstance(value, Mapping):
            raise ValueError("trace event must be an object")
        required = {
            "schema_version",
            "event_id",
            "run_id",
            "sequence",
            "event_type",
            "wall_time_ns",
            "monotonic_ns",
        }
        optional = {
            "step_id",
            "span_id",
            "parent_span_id",
            "causal_links",
            "attempt",
            "tool_name",
            "terminal_state",
            "failure",
        }
        if not required <= value.keys() or value.keys() - required - optional:
            raise ValueError("invalid trace event fields")
        links = value.get("causal_links", [])
        if not isinstance(links, (list, tuple)):
            raise ValueError("causal_links must be an array")
        return cls(
            event_id=value["event_id"],
            run_id=value["run_id"],
            sequence=value["sequence"],
            event_type=value["event_type"],
            wall_time_ns=value["wall_time_ns"],
            monotonic_ns=value["monotonic_ns"],
            schema_version=value["schema_version"],
            step_id=value.get("step_id"),
            span_id=value.get("span_id"),
            parent_span_id=value.get("parent_span_id"),
            causal_links=tuple(links),
            attempt=value.get("attempt"),
            tool_name=value.get("tool_name"),
            terminal_state=value.get("terminal_state"),
            failure=value.get("failure"),
        )

    @classmethod
    def from_json(cls, line: str) -> TraceEvent:
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid trace JSON: {exc.msg}") from exc
        if not isinstance(value, dict):
            raise ValueError("trace event must be a JSON object")
        return cls.from_dict(value)


def load_jsonl(
    source: str | Iterable[str], *, max_events: int = 100_000, max_line_bytes: int = 1_048_576
) -> list[TraceEvent]:
    """Parse bounded JSONL input; empty lines are ignored and order is retained."""
    if max_events < 0 or max_line_bytes < 1:
        raise ValueError("limits must be positive")
    lines = source.splitlines() if isinstance(source, str) else source
    events: list[TraceEvent] = []
    for line_number, line in enumerate(lines, 1):
        if not isinstance(line, str):
            raise ValueError(f"line {line_number} is not text")
        if not line.strip():
            continue
        if len(line.encode("utf-8")) > max_line_bytes:
            raise ValueError(f"line {line_number} exceeds {max_line_bytes} bytes")
        if len(events) >= max_events:
            raise ValueError(f"trace exceeds {max_events} events")
        events.append(TraceEvent.from_json(line))
    return events


def dump_jsonl(events: Iterable[TraceEvent]) -> str:
    """Encode events as stable JSONL with one final newline per event."""
    return "".join(event.to_json() + "\n" for event in events)

