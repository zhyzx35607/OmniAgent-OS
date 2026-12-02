"""Typed, bounded records for tool-effect provenance."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA_VERSION = 1
MAX_PAYLOAD_BYTES = 8192
MAX_REFERENCE_BYTES = 512
MAX_PARENTS = 32
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def stable_id(run_id: str, namespace: str, key: str) -> str:
    """Return a deterministic identifier scoped to a run and namespace."""
    for name, value in (("run_id", run_id), ("namespace", namespace), ("key", key)):
        if (
            not isinstance(value, str)
            or not value
            or "\0" in value
            or len(value.encode("utf-8")) > 1024
        ):
            raise ValueError(f"{name} must be a non-empty string up to 1024 bytes")
    if not _ID.fullmatch(run_id):
        raise ValueError("run_id must be 1-128 safe identifier characters")
    material = "\0".join((run_id, namespace, key)).encode("utf-8")
    return hashlib.sha256(material).hexdigest()[:32]


@dataclass(frozen=True)
class PayloadReference:
    uri: str
    sha256: str
    size_bytes: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.uri, str)
            or not self.uri
            or len(self.uri.encode("utf-8")) > MAX_REFERENCE_BYTES
        ):
            raise ValueError(f"payload reference URI must be 1-{MAX_REFERENCE_BYTES} bytes")
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError("payload reference sha256 must be 64 lowercase hexadecimal characters")
        if not isinstance(self.size_bytes, int) or self.size_bytes < 0:
            raise ValueError("payload reference size_bytes must be non-negative")


@dataclass(frozen=True)
class ProvenanceRecord:
    record_id: str
    run_id: str
    timestamp_ns: int
    parents: tuple[str, ...] = ()
    payload: dict[str, Any] = field(default_factory=dict)
    payload_ref: PayloadReference | None = None
    schema_version: int = SCHEMA_VERSION
    record_type: str = field(init=False, default="record")

    def __post_init__(self) -> None:
        for label, value in (("record_id", self.record_id), ("run_id", self.run_id)):
            if not isinstance(value, str) or not _ID.fullmatch(value):
                raise ValueError(f"{label} must be 1-128 safe identifier characters")
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported provenance schema version {self.schema_version}")
        if (
            not isinstance(self.timestamp_ns, int)
            or isinstance(self.timestamp_ns, bool)
            or self.timestamp_ns < 0
        ):
            raise ValueError("timestamp_ns must be a non-negative integer")
        if len(self.parents) > MAX_PARENTS or len(set(self.parents)) != len(self.parents):
            raise ValueError(f"parents must contain at most {MAX_PARENTS} unique identifiers")
        for parent in self.parents:
            if not isinstance(parent, str) or not _ID.fullmatch(parent):
                raise ValueError("parent identifiers must be 1-128 safe characters")
        if self.record_id in self.parents:
            raise ValueError("record cannot be its own parent")
        if not isinstance(self.payload, dict):
            raise ValueError("payload must be an object")
        try:
            encoded = json.dumps(
                self.payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError) as error:
            raise ValueError("payload must contain finite JSON values") from error
        if len(encoded) > MAX_PAYLOAD_BYTES:
            raise ValueError(f"payload exceeds {MAX_PAYLOAD_BYTES} encoded bytes")
        if self.payload and self.payload_ref is not None:
            raise ValueError("record must use inline payload or payload_ref, not both")
        object.__setattr__(self, "parents", tuple(self.parents))
        object.__setattr__(self, "payload", self.payload.copy())


@dataclass(frozen=True)
class DecisionRecord(ProvenanceRecord):
    record_type: str = field(init=False, default="decision")


@dataclass(frozen=True)
class InvocationRecord(ProvenanceRecord):
    record_type: str = field(init=False, default="invocation")


@dataclass(frozen=True)
class ObservationRecord(ProvenanceRecord):
    record_type: str = field(init=False, default="observation")


@dataclass(frozen=True)
class EffectRecord(ProvenanceRecord):
    record_type: str = field(init=False, default="effect")


type Record = DecisionRecord | InvocationRecord | ObservationRecord | EffectRecord
_TYPES: dict[str, type[ProvenanceRecord]] = {
    cls.record_type: cls
    for cls in (DecisionRecord, InvocationRecord, ObservationRecord, EffectRecord)
}


def record_to_dict(record: Record) -> dict[str, Any]:
    data = asdict(record)
    data["record_type"] = record.record_type
    return data


def record_from_dict(data: Any) -> Record:
    if not isinstance(data, dict):
        raise ValueError("provenance record must be a JSON object")
    record_type = data.get("record_type")
    cls = _TYPES.get(record_type)
    if cls is None:
        raise ValueError(f"unknown provenance record_type {record_type!r}")
    fields = {key: value for key, value in data.items() if key != "record_type"}
    reference = fields.get("payload_ref")
    if reference is not None:
        if not isinstance(reference, dict):
            raise ValueError("payload_ref must be an object")
        fields["payload_ref"] = PayloadReference(**reference)
    fields["parents"] = tuple(fields.get("parents", ()))
    try:
        return cls(**fields)
    except (TypeError, ValueError) as error:
        raise ValueError(f"invalid {record_type} record: {error}") from error
