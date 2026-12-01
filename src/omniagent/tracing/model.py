"""Versioned, vendor-neutral causal trace records."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA_VERSION = 1
MAX_ATTRIBUTE_BYTES = 4096
MAX_ATTRIBUTES = 64
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _valid_id(value: str, label: str) -> None:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"{label} must be 1-128 safe identifier characters")


def _bounded_attributes(attributes: dict[str, Any] | None) -> dict[str, Any]:
    if attributes is None:
        return {}
    if not isinstance(attributes, dict) or len(attributes) > MAX_ATTRIBUTES:
        raise ValueError(f"attributes must be an object with at most {MAX_ATTRIBUTES} entries")
    for key in attributes:
        if not isinstance(key, str) or not key or len(key.encode("utf-8")) > 128:
            raise ValueError("attribute keys must be non-empty strings up to 128 bytes")
    try:
        encoded = json.dumps(
            attributes, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("attributes must contain finite JSON values") from error
    if len(encoded) > MAX_ATTRIBUTE_BYTES:
        raise ValueError(f"attributes exceed {MAX_ATTRIBUTE_BYTES} encoded bytes")
    return attributes.copy()


@dataclass(frozen=True)
class TraceEvent:
    event_id: str
    run_id: str
    span_id: str
    timestamp_ns: int
    kind: str
    attributes: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        _valid_id(self.event_id, "event_id")
        _valid_id(self.run_id, "run_id")
        _valid_id(self.span_id, "span_id")
        _valid_id(self.kind, "kind")
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported event schema version {self.schema_version}")
        if not isinstance(self.timestamp_ns, int) or self.timestamp_ns < 0:
            raise ValueError("timestamp_ns must be a non-negative integer")
        object.__setattr__(self, "attributes", _bounded_attributes(self.attributes))


@dataclass(frozen=True)
class TraceSpan:
    span_id: str
    run_id: str
    name: str
    kind: str
    start_ns: int
    end_ns: int | None = None
    parent_span_id: str | None = None
    links: tuple[str, ...] = ()
    attributes: dict[str, Any] = field(default_factory=dict)
    status: str = "OK"
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        for label, value in (
            ("span_id", self.span_id),
            ("run_id", self.run_id),
            ("name", self.name),
            ("kind", self.kind),
        ):
            _valid_id(value, label)
        if self.parent_span_id is not None:
            _valid_id(self.parent_span_id, "parent_span_id")
        for link in self.links:
            _valid_id(link, "causal link")
        if self.span_id in self.links or self.parent_span_id == self.span_id:
            raise ValueError("span cannot link to itself")
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported span schema version {self.schema_version}")
        if not isinstance(self.start_ns, int) or self.start_ns < 0:
            raise ValueError("start_ns must be a non-negative integer")
        if self.end_ns is not None and (
            not isinstance(self.end_ns, int) or self.end_ns < self.start_ns
        ):
            raise ValueError("end_ns must be an integer no earlier than start_ns")
        if self.status not in {"OK", "ERROR", "CANCELLED", "INCOMPLETE"}:
            raise ValueError("unsupported span status")
        object.__setattr__(self, "links", tuple(self.links))
        object.__setattr__(self, "attributes", _bounded_attributes(self.attributes))


def record_to_dict(record: TraceSpan | TraceEvent) -> dict[str, Any]:
    result = asdict(record)
    if isinstance(record, TraceSpan):
        result["record_type"] = "span"
    else:
        result["record_type"] = "event"
    return result


def record_from_dict(data: dict[str, Any]) -> TraceSpan | TraceEvent:
    if not isinstance(data, dict):
        raise ValueError("trace record must be a JSON object")
    record_type = data.get("record_type")
    try:
        if record_type == "span":
            data = {key: value for key, value in data.items() if key != "record_type"}
            data["links"] = tuple(data.get("links", ()))
            return TraceSpan(**data)
        if record_type == "event":
            return TraceEvent(**{key: value for key, value in data.items() if key != "record_type"})
    except (TypeError, ValueError) as error:
        raise ValueError(f"invalid {record_type or 'unknown'} record: {error}") from error
    raise ValueError(f"unknown trace record_type {record_type!r}")
