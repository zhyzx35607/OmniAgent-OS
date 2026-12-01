"""Content-addressed agent artifact cache with explicit provenance checks."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import RLock
from typing import Any

KEY_VERSION = 1
RECORD_VERSION = 1
DEFAULT_MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
_INDEX_LOCKS_GUARD = RLock()
_INDEX_LOCKS: dict[str, RLock] = {}


def canonical_bytes(value: Any) -> bytes:
    """Serialize JSON-compatible input deterministically, rejecting non-finite numbers."""
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("artifact inputs must be finite JSON-compatible values") from error


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


@dataclass(frozen=True)
class ArtifactKey:
    digest: str
    input_digest: str
    tool_name: str
    tool_version: str
    policy_digest: str
    key_version: int = KEY_VERSION


def artifact_key(
    inputs: Any,
    *,
    tool_name: str,
    tool_version: str,
    policy: Any,
) -> ArtifactKey:
    """Build a versioned key from canonical inputs, tool identity, and policy."""
    if not tool_name or not tool_version:
        raise ValueError("tool name and version are required")
    input_digest = _digest(inputs)
    policy_digest = _digest(policy)
    material = {
        "key_version": KEY_VERSION,
        "input_digest": input_digest,
        "tool_name": tool_name,
        "tool_version": tool_version,
        "policy_digest": policy_digest,
    }
    return ArtifactKey(_digest(material), input_digest, tool_name, tool_version, policy_digest)


@dataclass(frozen=True)
class ArtifactRecord:
    record_version: int
    key: ArtifactKey
    value: Any
    value_digest: str
    provenance: dict[str, Any]
    created_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ReuseDecision:
    reusable: bool
    reason: str
    record: ArtifactRecord | None = None


class ArtifactCache:
    """Filesystem cache with atomic immutable objects and bounded LRU index."""

    def __init__(
        self,
        root: str | Path,
        *,
        max_entries: int = 1024,
        max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
    ) -> None:
        if max_entries < 1 or max_artifact_bytes < 1:
            raise ValueError("cache limits must be positive")
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.objects.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "index.json"
        self.max_entries = max_entries
        self.max_artifact_bytes = max_artifact_bytes

    def put(self, key: ArtifactKey, value: Any, *, provenance: dict[str, Any]) -> ArtifactRecord:
        value_digest = _digest(value)
        record = ArtifactRecord(RECORD_VERSION, key, value, value_digest,
                                dict(provenance), time.time())
        payload = canonical_bytes(record.to_dict())
        if len(payload) > self.max_artifact_bytes:
            raise ValueError("artifact exceeds configured size limit")
        target = self.objects / f"{key.digest}.json"
        self._atomic_create(target, payload)
        self._touch(key.digest)
        return record

    def lookup(self, key: ArtifactKey, *, context: dict[str, Any]) -> ReuseDecision:
        target = self.objects / f"{key.digest}.json"
        try:
            if target.stat().st_size > self.max_artifact_bytes:
                return ReuseDecision(False, "artifact_too_large")
            payload = target.read_bytes()
        except FileNotFoundError:
            return ReuseDecision(False, "cache_miss")
        try:
            data = json.loads(payload)
            record = self._record(data)
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            return ReuseDecision(False, "artifact_corrupt")
        if canonical_bytes(data) != payload or record.record_version != RECORD_VERSION:
            return ReuseDecision(False, "artifact_format_invalid")
        if record.key != key:
            return ReuseDecision(False, "key_mismatch")
        if _digest(record.value) != record.value_digest:
            return ReuseDecision(False, "value_digest_mismatch")
        if record.provenance.get("context") != context:
            return ReuseDecision(False, "execution_context_mismatch")
        if (record.key.input_digest != key.input_digest
                or record.key.tool_name != key.tool_name
                or record.key.tool_version != key.tool_version
                or record.key.policy_digest != key.policy_digest):
            return ReuseDecision(False, "provenance_mismatch")
        self._touch(key.digest)
        return ReuseDecision(True, "cache_hit", record)

    def get(self, key: ArtifactKey, *, context: dict[str, Any]) -> Any | None:
        decision = self.lookup(key, context=context)
        return decision.record.value if decision.reusable and decision.record else None

    @staticmethod
    def _record(data: Any) -> ArtifactRecord:
        if not isinstance(data, dict) or set(data) != {
            "record_version", "key", "value", "value_digest", "provenance", "created_at"
        }:
            raise ValueError("invalid artifact record")
        key_data = data["key"]
        if not isinstance(key_data, dict) or set(key_data) != {
            "digest", "input_digest", "tool_name", "tool_version", "policy_digest", "key_version"
        }:
            raise ValueError("invalid artifact key")
        key = ArtifactKey(**key_data)
        if (not isinstance(data["record_version"], int) or not isinstance(data["value_digest"], str)
                or not isinstance(data["provenance"], dict)
                or not isinstance(data["created_at"], (float, int))):
            raise ValueError("invalid artifact metadata")
        return ArtifactRecord(data["record_version"], key, data["value"], data["value_digest"],
                              data["provenance"], float(data["created_at"]))

    @staticmethod
    def _atomic_create(target: Path, payload: bytes) -> None:
        fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".artifact-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, target)
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary)

    def _touch(self, digest: str) -> None:
        with _INDEX_LOCKS_GUARD:
            lock = _INDEX_LOCKS.setdefault(str(self.index_path.resolve()), RLock())
        with lock:
            try:
                index = json.loads(self.index_path.read_text(encoding="utf-8"))
                entries = index if isinstance(index, list) else []
            except (FileNotFoundError, json.JSONDecodeError):
                entries = []
            entries = [item for item in entries if item != digest]
            entries.append(digest)
            retained = entries[-self.max_entries:]
            payload = canonical_bytes(retained)
            fd, temporary = tempfile.mkstemp(dir=self.root, prefix=".index-")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.index_path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            retained_set = set(retained)
            for path in self.objects.glob("*.json"):
                if path.stem not in retained_set:
                    path.unlink(missing_ok=True)
