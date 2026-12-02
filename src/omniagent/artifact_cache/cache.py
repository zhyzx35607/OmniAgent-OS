"""Immutable content-addressed tool results with explicit reuse controls."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

KEY_VERSION = 1
RECORD_VERSION = 1
DEFAULT_MAX_BYTES = 16 * 1024 * 1024
MAX_METADATA_BYTES = 64 * 1024
MAX_INDEX_BYTES = 256


def canonical_bytes(value: Any) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("cache values must be finite JSON-compatible data") from error


def _hash(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class ArtifactKey:
    digest: str
    input_digest: str
    tool_digest: str
    environment_digest: str
    policy_digest: str
    encoding_version: int = 1
    key_version: int = KEY_VERSION


@dataclass(frozen=True)
class ArtifactManifest:
    """Bounded identity and provenance envelope stored with each immutable value."""

    record_version: int
    key: dict[str, Any]
    value: Any
    provenance: dict[str, Any]
    created_at: float


def artifact_key(
    inputs: Any,
    *,
    tool: Any,
    environment: Any,
    policy: Any,
    encoding_version: int = 1,
) -> ArtifactKey:
    if isinstance(encoding_version, bool) or encoding_version < 1:
        raise ValueError("encoding_version must be positive")
    input_digest = _hash(canonical_bytes({"encoding_version": encoding_version, "inputs": inputs}))
    tool_digest = _hash(canonical_bytes(tool))
    environment_digest = _hash(canonical_bytes(environment))
    policy_digest = _hash(canonical_bytes(policy))
    material = {
        "key_version": KEY_VERSION,
        "encoding_version": encoding_version,
        "input_digest": input_digest,
        "tool_digest": tool_digest,
        "environment_digest": environment_digest,
        "policy_digest": policy_digest,
    }
    return ArtifactKey(_hash(canonical_bytes(material)), input_digest, tool_digest,
                       environment_digest, policy_digest, encoding_version)


@dataclass(frozen=True)
class Cacheability:
    deterministic: bool = True
    sensitive: bool = False
    side_effect_free: bool = True
    reason: str = ""

    @property
    def reusable(self) -> bool:
        return self.deterministic and not self.sensitive and self.side_effect_free

    @property
    def bypass_reason(self) -> str:
        if not self.deterministic:
            return "nondeterministic_tool"
        if self.sensitive:
            return "sensitive_value"
        if not self.side_effect_free:
            return "side_effecting_tool"
        return self.reason or "cache_disabled"


@dataclass(frozen=True)
class CacheDecision:
    reusable: bool
    reason: str
    value: Any = None
    provenance: dict[str, Any] | None = None
    outcome: str = "miss"


@dataclass(frozen=True)
class CacheEvent:
    event: str
    key: str
    run_id: str
    invocation_id: str | None
    reason: str
    source_run_id: str | None = None
    tool_provenance: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.event,
            "key": self.key,
            "run_id": self.run_id,
            "invocation_id": self.invocation_id,
            "reason": self.reason,
            "source_run_id": self.source_run_id,
            "tool_provenance": self.tool_provenance,
        }


class ArtifactCache:
    """Filesystem CAS. Object names are payload digests and publication is atomic."""

    def __init__(self, root: str | Path, *, max_artifact_bytes: int = DEFAULT_MAX_BYTES):
        if max_artifact_bytes < 1:
            raise ValueError("max_artifact_bytes must be positive")
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.objects.mkdir(parents=True, exist_ok=True)
        self.max_artifact_bytes = max_artifact_bytes
        self._invalidated: set[str] = set()

    def put(self, key: ArtifactKey, value: Any, *, provenance: dict[str, Any]) -> str:
        if not isinstance(provenance, dict):
            raise ValueError("provenance must be an object")
        metadata = canonical_bytes({"key": key.__dict__, "provenance": provenance})
        if len(metadata) > MAX_METADATA_BYTES:
            raise ValueError("artifact metadata exceeds configured size limit")
        payload = canonical_bytes({
            "record_version": RECORD_VERSION,
            "key": key.__dict__,
            "value": value,
            "provenance": provenance,
            "created_at": time.time(),
        })
        if len(payload) > self.max_artifact_bytes:
            raise ValueError("artifact exceeds configured size limit")
        digest = _hash(payload)
        target = self._path(digest)
        self._publish(target, payload)
        self._publish_index(key.digest, digest)
        return digest

    def lookup(self, key: ArtifactKey) -> CacheDecision:
        if key.digest in self._invalidated:
            return CacheDecision(False, "invalidated", outcome="invalidation")
        index = self._index_path(key.digest)
        try:
            encoded_index = self._read_bounded(index, MAX_INDEX_BYTES)
            if len(encoded_index) > MAX_INDEX_BYTES:
                return CacheDecision(False, "integrity_failure", outcome="corruption")
            data = json.loads(encoded_index)
            blob_digest = data["blob_digest"]
            if (not isinstance(blob_digest, str) or len(blob_digest) != 64
                    or any(char not in "0123456789abcdef" for char in blob_digest)):
                return CacheDecision(False, "integrity_failure", outcome="corruption")
            path = self._path(blob_digest)
            payload = self._read_bounded(path, self.max_artifact_bytes)
            if _hash(payload) != blob_digest:
                return CacheDecision(False, "integrity_failure", outcome="corruption")
            record = json.loads(payload)
            if canonical_bytes(record) != payload or record.get("record_version") != RECORD_VERSION:
                return CacheDecision(False, "integrity_failure", outcome="corruption")
            if record.get("key") != key.__dict__:
                return CacheDecision(False, "integrity_failure", outcome="corruption")
            if not isinstance(record.get("provenance"), dict):
                return CacheDecision(False, "integrity_failure", outcome="corruption")
            metadata = canonical_bytes({"key": record["key"], "provenance": record["provenance"]})
            if len(metadata) > MAX_METADATA_BYTES:
                return CacheDecision(False, "integrity_failure", outcome="corruption")
            return CacheDecision(
                True, "cache_hit", record.get("value"), record.get("provenance"), "hit"
            )
        except FileNotFoundError:
            return CacheDecision(False, "cache_miss", outcome="miss")
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            return CacheDecision(False, "integrity_failure", outcome="corruption")

    @staticmethod
    def _read_bounded(path: Path, maximum: int) -> bytes:
        """Read at most maximum+1 bytes, handling a concurrent file replacement safely."""
        with path.open("rb") as stream:
            payload = stream.read(maximum + 1)
        if len(payload) > maximum:
            raise ValueError("stored cache entry exceeds configured size limit")
        return payload

    def invalidate(self, key: ArtifactKey) -> bool:
        """Remove the lookup pointer. Immutable blobs are reclaimed by collect_orphans."""
        try:
            self._index_path(key.digest).unlink()
            self._invalidated.add(key.digest)
            return True
        except FileNotFoundError:
            return False

    def collect_orphans(self) -> list[str]:
        referenced = set()
        for index in self.root.glob("*.json"):
            try:
                data = json.loads(index.read_bytes())
                referenced.add(data["blob_digest"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
        removed = []
        for path in self.objects.glob("[0-9a-f][0-9a-f]*"):
            if path.name not in referenced:
                path.unlink(missing_ok=True)
                removed.append(path.name)
        return sorted(removed)

    def _index_path(self, key_digest: str) -> Path:
        return self.root / f"{key_digest}.json"

    def _path(self, digest: str) -> Path:
        return self.objects / digest

    @staticmethod
    def _publish(target: Path, payload: bytes) -> None:
        fd, temporary = tempfile.mkstemp(prefix=".cache-", dir=target.parent)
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

    def _publish_index(self, key_digest: str, blob_digest: str) -> None:
        payload = canonical_bytes({"blob_digest": blob_digest})
        fd, temporary = tempfile.mkstemp(prefix=".index-", dir=self.root)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self._index_path(key_digest))
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
