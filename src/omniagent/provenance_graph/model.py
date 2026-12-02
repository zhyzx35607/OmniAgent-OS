"""Versioned records for the append-only agent provenance graph."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Any

SCHEMA_VERSION = 1
NODE_TYPES = frozenset({"run", "tool_invocation", "input", "output", "decision"})
EDGE_TYPES = frozenset({"contains", "consumes", "produces", "informs", "depends_on"})
_KEY = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("record content must be finite JSON data") from error


def _identity(kind: str, content: dict[str, Any]) -> str:
    return hashlib.sha256(kind.encode() + b"\0" + _canonical(content)).hexdigest()


@dataclass(frozen=True)
class Node:
    node_id: str
    node_type: str
    run_id: str
    key: str
    content: dict[str, Any]
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported provenance graph schema version {self.schema_version}")
        if self.node_type not in NODE_TYPES:
            raise ValueError(f"unknown node_type {self.node_type!r}")
        for label, value in (("run_id", self.run_id), ("key", self.key)):
            if not isinstance(value, str) or not _KEY.fullmatch(value):
                raise ValueError(f"{label} must be 1-128 safe identifier characters")
        if not isinstance(self.content, dict):
            raise ValueError("content must be a JSON object")
        _canonical(self.content)
        object.__setattr__(self, "content", dict(self.content))
        if self.node_id != self.identity(self.node_type, self.run_id, self.key, self.content):
            raise ValueError("node_id does not match stable content identity")

    @staticmethod
    def identity(node_type: str, run_id: str, key: str, content: dict[str, Any]) -> str:
        return _identity(
            "node", {"node_type": node_type, "run_id": run_id, "key": key, "content": content}
        )

    @classmethod
    def create(
        cls, node_type: str, run_id: str, key: str, content: dict[str, Any] | None = None
    ) -> Node:
        body = {} if content is None else content
        return cls(cls.identity(node_type, run_id, key, body), node_type, run_id, key, body)


@dataclass(frozen=True)
class Edge:
    edge_id: str
    edge_type: str
    run_id: str
    source: str
    target: str
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported provenance graph schema version {self.schema_version}")
        if self.edge_type not in EDGE_TYPES:
            raise ValueError(f"unknown edge_type {self.edge_type!r}")
        for label, value in (
            ("run_id", self.run_id),
            ("source", self.source),
            ("target", self.target),
        ):
            if not isinstance(value, str) or not _KEY.fullmatch(value):
                if label == "run_id":
                    raise ValueError(f"{label} must be 1-128 safe identifier characters")
                if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                    raise ValueError(f"{label} must be a 64-character node identity")
        if self.source == self.target:
            raise ValueError("self edges are not allowed")
        if self.edge_id != self.identity(self.edge_type, self.run_id, self.source, self.target):
            raise ValueError("edge_id does not match stable content identity")

    @staticmethod
    def identity(edge_type: str, run_id: str, source: str, target: str) -> str:
        return _identity(
            "edge", {"edge_type": edge_type, "run_id": run_id, "source": source, "target": target}
        )

    @classmethod
    def create(cls, edge_type: str, run_id: str, source: str, target: str) -> Edge:
        return cls(
            cls.identity(edge_type, run_id, source, target), edge_type, run_id, source, target
        )


Record = Node | Edge


def record_to_dict(record: Record) -> dict[str, Any]:
    data = asdict(record)
    data["record_type"] = "node" if isinstance(record, Node) else "edge"
    return data


def record_from_dict(data: Any) -> Record:
    if not isinstance(data, dict):
        raise ValueError("graph record must be a JSON object")
    kind = data.get("record_type")
    cls = Node if kind == "node" else Edge if kind == "edge" else None
    if cls is None:
        raise ValueError(f"unknown record_type {kind!r}")
    fields = {key: value for key, value in data.items() if key != "record_type"}
    try:
        return cls(**fields)
    except (TypeError, ValueError) as error:
        raise ValueError(f"invalid {kind} record: {error}") from error
