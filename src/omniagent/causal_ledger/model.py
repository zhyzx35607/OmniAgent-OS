"""Versioned event and causal-reference records."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any

SCHEMA_VERSION = 1
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
MAX_PAYLOAD_BYTES = 262_144


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("payload object keys must be strings")
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _canonical_value(value: Any, active: set[int] | None = None) -> Any:
    if active is None:
        active = set()
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("JSON object keys must be strings")
        identity = id(value)
        if identity in active:
            raise ValueError("JSON data cannot contain circular references")
        active.add(identity)
        try:
            return {key: _canonical_value(item, active) for key, item in value.items()}
        finally:
            active.remove(identity)
    if isinstance(value, (list, tuple)):
        identity = id(value)
        if identity in active:
            raise ValueError("JSON data cannot contain circular references")
        active.add(identity)
        try:
            return [_canonical_value(item, active) for item in value]
        finally:
            active.remove(identity)
    return value


class EventKind(StrEnum):
    RUN_STARTED = "run_started"
    RUN_FINISHED = "run_finished"
    AGENT_STARTED = "agent_started"
    AGENT_FINISHED = "agent_finished"
    TOOL_STARTED = "tool_started"
    TOOL_FINISHED = "tool_finished"
    ORCHESTRATION = "orchestration"


def canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(_canonical_value(value), sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError("value must contain finite JSON data") from error


@dataclass(frozen=True, order=True)
class CausalReference:
    event_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.event_id, str) or not re.fullmatch(r"[0-9a-f]{64}", self.event_id):
            raise ValueError("causal reference must be a SHA-256 event ID")


@dataclass(frozen=True)
class Event:
    event_id: str
    run_id: str
    actor_id: str
    actor_type: str
    sequence: int
    kind: EventKind
    parents: tuple[CausalReference, ...] = ()
    payload: Mapping[str, Any] | None = None
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported event schema version {self.schema_version!r}")
        for name, value in (("run_id", self.run_id), ("actor_id", self.actor_id)):
            if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
                raise ValueError(f"{name} must be 1-128 safe identifier characters")
        if self.actor_type not in {"orchestrator", "agent", "tool"}:
            raise ValueError("actor_type must be orchestrator, agent, or tool")
        if type(self.sequence) is not int or self.sequence < 1:
            raise ValueError("sequence must be a positive integer")
        try:
            kind = EventKind(self.kind)
        except (ValueError, TypeError) as error:
            raise ValueError(f"unsupported event kind {self.kind!r}") from error
        object.__setattr__(self, "kind", kind)
        expected_actor_type = {
            EventKind.RUN_STARTED: "orchestrator",
            EventKind.RUN_FINISHED: "orchestrator",
            EventKind.AGENT_STARTED: "agent",
            EventKind.AGENT_FINISHED: "agent",
            EventKind.TOOL_STARTED: "tool",
            EventKind.TOOL_FINISHED: "tool",
            EventKind.ORCHESTRATION: "orchestrator",
        }[kind]
        if self.actor_type != expected_actor_type:
            raise ValueError(f"{kind.value} events require actor_type {expected_actor_type}")
        if not isinstance(self.parents, (tuple, list)):
            raise ValueError("parents must be a sequence of causal references")
        parents = tuple(parent if isinstance(parent, CausalReference)
                        else CausalReference(parent) for parent in self.parents)
        if len(set(parents)) != len(parents):
            raise ValueError("parents must be unique")
        parents = tuple(sorted(parents))
        object.__setattr__(self, "parents", parents)
        body = {} if self.payload is None else self.payload
        if not isinstance(body, Mapping):
            raise ValueError("payload must be an object")
        encoded_body = canonical_json(body)
        if len(encoded_body) > MAX_PAYLOAD_BYTES:
            raise ValueError("payload exceeds maximum encoded size")
        frozen_body = _freeze(json.loads(encoded_body))
        object.__setattr__(self, "payload", frozen_body)
        if self.event_id != self.identity(self.run_id, self.actor_id, self.actor_type,
                                          self.sequence, kind, parents, frozen_body):
            raise ValueError("event_id does not match deterministic event identity")

    @staticmethod
    def identity(run_id: str, actor_id: str, actor_type: str, sequence: int,
                 kind: EventKind | str, parents: tuple[CausalReference | str, ...],
                 payload: Mapping[str, Any]) -> str:
        parent_ids = sorted(
            parent.event_id if isinstance(parent, CausalReference) else parent
            for parent in parents
        )
        body = {"run_id": run_id, "actor_id": actor_id, "actor_type": actor_type,
                "sequence": sequence, "kind": str(kind),
                "parents": parent_ids, "payload": payload}
        return hashlib.sha256(b"omniagent-causal-event-v1\0" + canonical_json(body)).hexdigest()

    @classmethod
    def create(cls, run_id: str, actor_id: str, actor_type: str, sequence: int,
               kind: EventKind | str, parents: tuple[CausalReference, ...] = (),
               payload: Mapping[str, Any] | None = None) -> Event:
        event_kind = EventKind(kind)
        parent_refs = tuple(parent if isinstance(parent, CausalReference)
                            else CausalReference(parent) for parent in parents)
        body = {} if payload is None else payload
        return cls(cls.identity(run_id, actor_id, actor_type, sequence, event_kind,
                                parent_refs, body), run_id, actor_id, actor_type,
                   sequence, event_kind, parent_refs, body)

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": self.schema_version, "event_id": self.event_id,
                "run_id": self.run_id, "actor_id": self.actor_id,
                "actor_type": self.actor_type, "sequence": self.sequence,
                "kind": self.kind.value, "parents": [parent.event_id for parent in self.parents],
                "payload": json.loads(canonical_json(self.payload))}

    @classmethod
    def from_dict(cls, value: Any) -> Event:
        if not isinstance(value, dict):
            raise ValueError("event must be a JSON object")
        required = {"schema_version", "event_id", "run_id", "actor_id", "actor_type",
                    "sequence", "kind", "parents", "payload"}
        if set(value) != required:
            raise ValueError("event fields do not match schema")
        parents = value["parents"]
        if not isinstance(parents, list):
            raise ValueError("parents must be a JSON array")
        return cls(value["event_id"], value["run_id"], value["actor_id"],
                   value["actor_type"], value["sequence"], value["kind"],
                   tuple(CausalReference(parent) for parent in parents),
                   value["payload"], value["schema_version"])
