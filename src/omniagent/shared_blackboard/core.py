"""Append-only, versioned shared facts with compare-and-swap semantics."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EVENT_VERSION = 1
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


class BlackboardConflict(ValueError):
    """Expected revision differed from the current record revision."""

    def __init__(self, key: str, expected: int, actual: int):
        super().__init__(f"revision conflict for {key}: expected {expected}, actual {actual}")
        self.code = "revision_conflict"
        self.key = key
        self.expected = expected
        self.actual = actual

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "key": self.key,
            "expected": self.expected,
            "actual": self.actual,
        }


@dataclass(frozen=True)
class Record:
    task_id: str
    key: str
    value: Any
    revision: int
    agent_id: str
    timestamp: str
    source: str
    sequence: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": EVENT_VERSION,
            "task_id": self.task_id,
            "key": self.key,
            "value": self.value,
            "revision": self.revision,
            "agent_id": self.agent_id,
            "timestamp": self.timestamp,
            "source": self.source,
            "sequence": self.sequence,
        }


@dataclass(frozen=True)
class Event:
    sequence: int
    task_id: str
    key: str
    value: Any
    revision: int
    expected_revision: int
    agent_id: str
    timestamp: str
    source: str

    def to_dict(self) -> dict[str, Any]:
        body = {
            "version": EVENT_VERSION,
            "sequence": self.sequence,
            "task_id": self.task_id,
            "key": self.key,
            "value": self.value,
            "revision": self.revision,
            "expected_revision": self.expected_revision,
            "agent_id": self.agent_id,
            "timestamp": self.timestamp,
            "source": self.source,
        }
        return {**body, "sha256": hashlib.sha256(canonical(body)).hexdigest()}


class SharedBlackboard:
    """Thread/process-safe JSONL event store, serialized with an advisory file lock."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")

    def _read(self) -> tuple[list[dict[str, Any]], dict[tuple[str, str], Record]]:
        if not self.path.exists():
            return [], {}
        events: list[dict[str, Any]] = []
        state: dict[tuple[str, str], Record] = {}
        with self.path.open("r", encoding="utf-8") as stream:
            for line in stream:
                if not line.strip():
                    continue
                event = json.loads(line)
                _validate_event(event, len(events) + 1)
                identity = (event["task_id"], event["key"])
                current = state.get(identity)
                actual = current.revision if current else 0
                if event["expected_revision"] != actual or event["revision"] != actual + 1:
                    raise ValueError("event stream contains a non-reconcilable revision")
                state[identity] = Record(
                    event["task_id"], event["key"], event["value"], event["revision"],
                    event["agent_id"], event["timestamp"], event["source"], event["sequence"]
                )
                events.append(event)
        return events, state

    def publish(
        self, task_id: str, key: str, value: Any, *, expected_revision: int,
        agent_id: str, source: str, timestamp: str | None = None,
    ) -> Record:
        _validate_identity(task_id, "task_id")
        _validate_identity(key, "key")
        _validate_identity(agent_id, "agent_id")
        _validate_identity(source, "source")
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 0
        ):
            raise ValueError("expected_revision must be a non-negative integer")
        canonical(value)
        when = timestamp or datetime.now(UTC).isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        )
        _validate_timestamp(when)
        self.lock_path.touch(exist_ok=True)
        with self.lock_path.open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            events, state = self._read()
            identity = (task_id, key)
            current = state.get(identity)
            actual = current.revision if current else 0
            if actual != expected_revision:
                raise BlackboardConflict(key, expected_revision, actual)
            event = Event(len(events) + 1, task_id, key, value, actual + 1,
                          expected_revision, agent_id, when, source).to_dict()
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(canonical(event).decode() + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            return Record(task_id, key, value, actual + 1, agent_id, when, source, len(events) + 1)

    def query(
        self, *, task_id: str | None = None, key: str | None = None,
        author: str | None = None, version: int | None = None,
        offset: int = 0, limit: int = 100,
    ) -> list[Record]:
        if (
            isinstance(offset, bool)
            or not isinstance(offset, int)
            or offset < 0
            or isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 1000
        ):
            raise ValueError("offset must be non-negative and limit must be between 1 and 1000")
        for value, field in ((task_id, "task_id"), (key, "key"), (author, "author")):
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError(f"{field} must be a non-empty string")
        if version is not None and (
            isinstance(version, bool) or not isinstance(version, int) or version < 1
        ):
            raise ValueError("version must be a positive integer")
        events, _ = self._read()
        records = [
            Record(
                event["task_id"], event["key"], event["value"], event["revision"],
                event["agent_id"], event["timestamp"], event["source"], event["sequence"]
            )
            for event in events
        ]
        records.sort(key=lambda item: (item.task_id, item.key, item.revision))
        filtered = [record for record in records if
                    (task_id is None or record.task_id == task_id) and
                    (key is None or record.key == key) and
                    (author is None or record.agent_id == author) and
                    (version is None or record.revision == version)]
        return filtered[offset:offset + limit]

    def export(self) -> bytes:
        events, _ = self._read()
        return b"".join(canonical(event) + b"\n" for event in events)

    @classmethod
    def import_stream(cls, path: str | Path, stream: bytes | str) -> SharedBlackboard:
        raw = stream.encode() if isinstance(stream, str) else stream
        if not isinstance(raw, bytes):
            raise TypeError("stream must be bytes or string")
        events: list[dict[str, Any]] = []
        state: dict[tuple[str, str], int] = {}
        for line in raw.splitlines():
            if not line:
                continue
            event = json.loads(line)
            _validate_event(event, len(events) + 1)
            identity = (event["task_id"], event["key"])
            actual = state.get(identity, 0)
            if event["expected_revision"] != actual or event["revision"] != actual + 1:
                raise ValueError("event stream contains a non-reconcilable revision")
            state[identity] = event["revision"]
            events.append(event)
        target = cls(path)
        with target.lock_path.open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            temporary = target.path.with_name(target.path.name + ".tmp")
            try:
                with temporary.open("wb") as output:
                    output.write(b"".join(canonical(event) + b"\n" for event in events))
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, target.path)
            finally:
                temporary.unlink(missing_ok=True)
        return target

    def replay(self) -> list[Record]:
        _, state = self._read()
        return sorted(state.values(), key=lambda item: (item.task_id, item.key))


def _validate_identity(value: Any, field: str) -> None:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"invalid {field}")


def _validate_timestamp(value: Any) -> None:
    if not isinstance(value, str):
        raise ValueError("timestamp must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("timestamp must be an ISO-8601 string") from error
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")


def _validate_event(event: Any, expected_sequence: int) -> None:
    fields = {"version", "sequence", "task_id", "key", "value", "revision", "expected_revision",
              "agent_id", "timestamp", "source", "sha256"}
    if not isinstance(event, dict) or set(event) != fields:
        raise ValueError("invalid event fields")
    body = {name: event[name] for name in fields if name != "sha256"}
    if (
        isinstance(event["version"], bool)
        or event["version"] != EVENT_VERSION
        or isinstance(event["sequence"], bool)
        or not isinstance(event["sequence"], int)
        or event["sequence"] != expected_sequence
    ):
        raise ValueError("unsupported version or non-contiguous sequence")
    if not isinstance(event["sha256"], str):
        raise ValueError("event hash mismatch")
    if event["sha256"] != hashlib.sha256(canonical(body)).hexdigest():
        raise ValueError("event hash mismatch")
    for field in ("task_id", "key", "agent_id", "source"):
        _validate_identity(event[field], field)
    _validate_timestamp(event["timestamp"])
    for field in ("revision", "expected_revision"):
        if isinstance(event[field], bool) or not isinstance(event[field], int) or event[field] < 0:
            raise ValueError(f"invalid {field}")
    canonical(event["value"])
