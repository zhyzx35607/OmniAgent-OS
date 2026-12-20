"""Versioned handoff events, bounded context manifests, and deterministic recovery."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EVENT_VERSION = 1
MAX_INLINE_BYTES = 16_384
MAX_ARTIFACTS = 128
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class Conflict(ValueError):
    """A deterministic protocol conflict with machine-readable details."""

    def __init__(self, code: str, message: str, *, operation_id: str | None = None):
        super().__init__(message)
        self.code = code
        self.operation_id = operation_id

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "operation_id": self.operation_id}


@dataclass(frozen=True)
class Manifest:
    """Small inline context plus immutable persisted artifact references."""

    inline: Any = field(default_factory=dict)
    artifacts: tuple[dict[str, Any], ...] = ()
    version: int = EVENT_VERSION

    def __post_init__(self) -> None:
        if self.version != EVENT_VERSION:
            raise ValueError("unsupported manifest version")
        encoded = _canonical(self.inline)
        if len(encoded) > MAX_INLINE_BYTES:
            raise ValueError("inline context exceeds byte limit; persist it as an artifact")
        if not isinstance(self.artifacts, (list, tuple)):
            raise ValueError("artifact references must be an array")
        if len(self.artifacts) > MAX_ARTIFACTS:
            raise ValueError("artifact reference count exceeds limit")
        for artifact in self.artifacts:
            if not isinstance(artifact, dict):
                raise ValueError("artifact reference must be an object")
            if set(artifact) != {"uri", "sha256", "byte_length"}:
                raise ValueError("artifact reference requires uri, sha256, and byte_length")
            if not isinstance(artifact["uri"], str) or not artifact["uri"]:
                raise ValueError("artifact uri must be a non-empty string")
            if not re.fullmatch(r"[0-9a-f]{64}", str(artifact["sha256"])):
                raise ValueError("artifact sha256 must be a lowercase SHA-256 digest")
            if (
                isinstance(artifact["byte_length"], bool)
                or not isinstance(artifact["byte_length"], int)
                or artifact["byte_length"] < 0
            ):
                raise ValueError("artifact byte_length must be a non-negative integer")

    def to_dict(self) -> dict[str, Any]:
        inline = self.inline
        return {
            "version": self.version,
            "inline": inline,
            "inline_sha256": hashlib.sha256(_canonical(inline)).hexdigest(),
            "artifacts": [dict(item) for item in self.artifacts],
        }

    @classmethod
    def from_dict(cls, value: Any) -> Manifest:
        if not isinstance(value, dict) or set(value) != {
            "version",
            "inline",
            "inline_sha256",
            "artifacts",
        }:
            raise ValueError("invalid context manifest fields")
        if not isinstance(value["artifacts"], (list, tuple)):
            raise ValueError("artifact references must be an array")
        manifest = cls(value["inline"], tuple(value["artifacts"]), value["version"])
        if value["inline_sha256"] != hashlib.sha256(_canonical(manifest.inline)).hexdigest():
            raise ValueError("inline context hash mismatch")
        return manifest


@dataclass
class Projection:
    owners: dict[str, str] = field(default_factory=dict)
    pending: dict[str, dict[str, Any]] = field(default_factory=dict)
    operations: dict[str, dict[str, Any]] = field(default_factory=dict)
    accepted: set[str] = field(default_factory=set)
    terminal: dict[str, dict[str, Any]] = field(default_factory=dict)
    sequence: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "owners": dict(sorted(self.owners.items())),
            "pending": dict(sorted(self.pending.items())),
            "operations": dict(sorted(self.operations.items())),
            "accepted": sorted(self.accepted),
            "terminal": dict(sorted(self.terminal.items())),
            "sequence": self.sequence,
        }


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _validate_event(event: Any, expected_sequence: int) -> tuple[str, dict[str, Any]]:
    if not isinstance(event, dict) or set(event) != {
        "version",
        "sequence",
        "kind",
        "data",
        "sha256",
    }:
        raise ValueError("invalid event fields")
    body = {key: event[key] for key in ("version", "sequence", "kind", "data")}
    if event["version"] != EVENT_VERSION or event["sequence"] != expected_sequence:
        raise ValueError("unsupported version or non-contiguous sequence")
    if event["sha256"] != hashlib.sha256(_canonical(body)).hexdigest():
        raise ValueError("event hash mismatch")
    if event["kind"] not in {"prepare", "accept", "commit", "abort"} or not isinstance(
        event["data"], dict
    ):
        raise ValueError("invalid event kind or data")
    return event["kind"], event["data"]


def _apply(state: Projection, event: dict[str, Any]) -> None:
    kind, data = _validate_event(event, state.sequence + 1)
    required = {"operation_id", "task_id", "from_agent", "to_agent", "expected_owner", "manifest"}
    operation_id = data.get("operation_id")
    if not isinstance(operation_id, str) or not _ID.fullmatch(operation_id):
        raise Conflict(
            "invalid_operation_id", "invalid operation identifier", operation_id=operation_id
        )
    try:
        if kind == "prepare":
            if set(data) != required:
                raise ValueError("invalid prepare fields")
            if operation_id in state.operations:
                if state.operations[operation_id] == {"kind": kind, "data": data}:
                    state.sequence += 1
                    return
                raise Conflict(
                    "operation_id_reuse",
                    "operation id reused with different contents",
                    operation_id=operation_id,
                )
            Manifest.from_dict(data["manifest"])
            task, source, target, expected = (
                data[k] for k in ("task_id", "from_agent", "to_agent", "expected_owner")
            )
            if (
                any(
                    not isinstance(v, str) or not _ID.fullmatch(v)
                    for v in (task, source, target, expected)
                )
                or source == target
            ):
                raise ValueError("invalid task or agent identity")
            actual = state.owners.setdefault(task, expected)
            if actual != expected or source != expected:
                raise Conflict(
                    "stale_owner",
                    f"expected {expected}; current owner is {actual}",
                    operation_id=operation_id,
                )
            if task in state.pending:
                raise Conflict(
                    "transfer_in_progress",
                    "task already has a prepared transfer",
                    operation_id=operation_id,
                )
            state.pending[task] = dict(data)
            state.operations[operation_id] = {"kind": "prepare", "data": data}
        else:
            prior = state.operations.get(operation_id)
            if prior and prior["kind"] == kind and prior["data"] == data:
                state.sequence += 1
                return
            if kind == "accept" and operation_id in state.accepted:
                prepared = state.operations[operation_id]["data"]
                expected_acceptance = {
                    "operation_id": operation_id,
                    "task_id": prepared["task_id"],
                    "agent_id": prepared["to_agent"],
                }
                if data == expected_acceptance:
                    state.sequence += 1
                    return
            if kind in {"commit", "abort"}:
                terminal = state.terminal.get(operation_id)
                if terminal and terminal["kind"] == kind and terminal["data"] == data:
                    state.sequence += 1
                    return
            if prior is None or prior["kind"] != "prepare":
                raise Conflict(
                    "missing_prepare", f"{kind} has no matching prepare", operation_id=operation_id
                )
            prepared = prior["data"]
            task = prepared["task_id"]
            current = state.pending.get(task)
            if current != prepared:
                raise Conflict(
                    "stale_transition",
                    "transition no longer matches pending handoff",
                    operation_id=operation_id,
                )
            if kind == "accept":
                if (
                    set(data) != {"operation_id", "task_id", "agent_id"}
                    or data["task_id"] != task
                    or data["agent_id"] != prepared["to_agent"]
                ):
                    raise Conflict(
                        "wrong_recipient",
                        "acceptance does not match intended recipient",
                        operation_id=operation_id,
                    )
            elif kind == "commit":
                if set(data) != {"operation_id", "task_id"} or data["task_id"] != task:
                    raise ValueError("invalid commit fields")
                if operation_id not in state.accepted:
                    raise Conflict(
                        "not_accepted",
                        "handoff cannot commit before acceptance",
                        operation_id=operation_id,
                    )
            else:
                if set(data) != {"operation_id", "task_id"} or data["task_id"] != task:
                    raise ValueError("invalid abort fields")
            if kind == "commit":
                state.owners[task] = prepared["to_agent"]
                state.pending.pop(task)
            elif kind == "abort":
                state.pending.pop(task)
            else:
                state.accepted.add(operation_id)
            if kind in {"commit", "abort"}:
                state.terminal[operation_id] = {"kind": kind, "data": data}
        state.sequence += 1
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, Conflict):
            raise
        raise Conflict("invalid_transition", str(exc), operation_id=operation_id) from exc


def replay(path: str | Path) -> Projection:
    state = Projection()
    source = Path(path)
    if not source.exists():
        return state
    with source.open("rb") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
        try:
            lines = stream.readlines()
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    for number, line in enumerate(lines, 1):
        try:
            _apply(state, json.loads(line))
        except (ValueError, json.JSONDecodeError) as exc:
            raise Conflict("corrupt_journal", f"line {number}: {exc}") from exc
    return state


class HandoffJournal:
    """Append-only process-safe JSONL journal; every transition is fsynced."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)

    def inspect(self) -> Projection:
        return replay(self.path)

    def record(self, kind: str, **data: Any) -> Projection:
        if kind not in {"prepare", "accept", "commit", "abort"}:
            raise ValueError("kind must be prepare, accept, commit, or abort")
        with self.path.open("a+", encoding="utf-8") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                stream.seek(0)
                state = Projection()
                for number, line in enumerate(stream, 1):
                    try:
                        _apply(state, json.loads(line))
                    except (ValueError, json.JSONDecodeError) as exc:
                        raise Conflict("corrupt_journal", f"line {number}: {exc}") from exc
                event_body = {
                    "version": EVENT_VERSION,
                    "sequence": state.sequence + 1,
                    "kind": kind,
                    "data": data,
                }
                event = {**event_body, "sha256": hashlib.sha256(_canonical(event_body)).hexdigest()}
                _apply(state, event)
                stream.seek(0, os.SEEK_END)
                stream.write(_canonical(event).decode() + "\n")
                stream.flush()
                os.fsync(stream.fileno())
                return state
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
