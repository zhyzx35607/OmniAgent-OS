"""Canonical content-addressed artifact and edge records."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Any

KINDS = frozenset({"task", "input", "tool_call", "output"})
RELATIONS = frozenset({"contains", "consumes", "invokes", "produces", "derives_from"})
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")


def canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("value must contain finite JSON data") from error


def digest_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _identity(domain: str, value: Any) -> str:
    return digest_bytes(domain.encode("ascii") + b"\0" + canonical_json(value))


@dataclass(frozen=True)
class Artifact:
    artifact_id: str
    kind: str
    run_id: str
    key: str
    content: dict[str, Any]
    payload_digest: str | None = None
    parents: tuple[str, ...] = ()
    schema_version: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.schema_version, int) or isinstance(self.schema_version, bool):
            raise ValueError("unsupported artifact schema version")
        if self.schema_version != 1:
            raise ValueError("unsupported artifact schema version")
        if self.kind not in KINDS:
            raise ValueError(f"unknown artifact kind {self.kind!r}")
        for name, value in (("run_id", self.run_id), ("key", self.key)):
            if not isinstance(value, str) or not _ID.fullmatch(value):
                raise ValueError(f"{name} must be 1-128 safe identifier characters")
        if not isinstance(self.content, dict) or any(
            not isinstance(key, str) for key in self.content
        ):
            raise ValueError("content must be a JSON object")
        canonical_json(self.content)
        if self.payload_digest is not None and (not isinstance(self.payload_digest, str)
                                                or not _HASH.fullmatch(self.payload_digest)):
            raise ValueError("payload_digest must be a lowercase SHA-256 digest")
        if len(set(self.parents)) != len(self.parents) or any(
            not isinstance(parent, str) or not _HASH.fullmatch(parent) for parent in self.parents
        ):
            raise ValueError("parents must contain unique artifact SHA-256 identities")
        if self.artifact_id != self.identity(self.kind, self.run_id, self.key,
                                             self.content, self.payload_digest, self.parents):
            raise ValueError("artifact_id does not match stable content identity")
        object.__setattr__(self, "content", dict(self.content))
        object.__setattr__(self, "parents", tuple(self.parents))

    @staticmethod
    def identity(kind: str, run_id: str, key: str, content: dict[str, Any],
                 payload_digest: str | None = None, parents: tuple[str, ...] = ()) -> str:
        return _identity("artifact", {"kind": kind, "run_id": run_id, "key": key,
                                       "content": content, "payload_digest": payload_digest,
                                       "parents": sorted(parents)})

    @classmethod
    def create(cls, kind: str, run_id: str, key: str, content: dict[str, Any] | None = None,
               payload_digest: str | None = None, parents: tuple[str, ...] = ()) -> Artifact:
        body = {} if content is None else content
        identity = cls.identity(kind, run_id, key, body, payload_digest, parents)
        return cls(identity, kind, run_id, key, body, payload_digest, parents)


@dataclass(frozen=True)
class Edge:
    edge_id: str
    relation: str
    source: str
    target: str
    schema_version: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.schema_version, int) or isinstance(self.schema_version, bool):
            raise ValueError("unsupported edge schema version")
        if self.schema_version != 1 or self.relation not in RELATIONS:
            raise ValueError("unsupported schema version or provenance relation")
        if not _HASH.fullmatch(self.source) or not _HASH.fullmatch(self.target):
            raise ValueError("edge endpoints must be SHA-256 artifact identities")
        if self.source == self.target:
            raise ValueError("self edges are not allowed")
        if self.edge_id != self.identity(self.relation, self.source, self.target):
            raise ValueError("edge_id does not match stable content identity")

    @staticmethod
    def identity(relation: str, source: str, target: str) -> str:
        return _identity("edge", {"relation": relation, "source": source, "target": target})

    @classmethod
    def create(cls, relation: str, source: str, target: str) -> Edge:
        return cls(cls.identity(relation, source, target), relation, source, target)


def record_dict(record: Artifact | Edge) -> dict[str, Any]:
    return {"record_type": "artifact" if isinstance(record, Artifact) else "edge",
            **asdict(record)}

