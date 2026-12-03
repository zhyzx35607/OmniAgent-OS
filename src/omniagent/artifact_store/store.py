"""Streaming immutable artifact blobs with validated provenance references."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

SCHEMA_VERSION = 1
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_MEDIA_TYPE_RE = re.compile(r"^[\w!#$&^_.+-]+/[\w!#$&^_.+-]+(?:\s*;[^\r\n]+)?$")
_CHUNK_SIZE = 1024 * 1024


class ArtifactStoreError(Exception):
    """Base class for artifact storage failures."""


class IntegrityError(ArtifactStoreError):
    """Stored bytes do not match their reference."""


class SizeLimitError(ArtifactStoreError):
    """The configured artifact size bound was exceeded."""


class QuotaExceededError(SizeLimitError):
    """The run-scoped storage quota would be exceeded."""


class UnauthorizedArtifactError(ArtifactStoreError):
    """The caller is not authorized to resolve the requested run artifact."""


@dataclass(frozen=True)
class ArtifactRef:
    """Portable versioned reference to an immutable artifact blob."""

    digest: str
    size: int
    media_type: str
    producer_run: str
    run_scope: str
    provenance: Mapping[str, Any]
    schema_version: int = SCHEMA_VERSION
    task_id: str = "default"
    parent_digests: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError("unsupported artifact reference schema version")
        if not isinstance(self.digest, str) or not _DIGEST_RE.fullmatch(self.digest):
            raise ValueError("digest must be a sha256 digest")
        if isinstance(self.size, bool) or not isinstance(self.size, int) or self.size < 0:
            raise ValueError("size must be a non-negative integer")
        if not isinstance(self.media_type, str) or not _MEDIA_TYPE_RE.fullmatch(self.media_type):
            raise ValueError("invalid media type")
        if not isinstance(self.producer_run, str) or not self.producer_run:
            raise ValueError("producer run is required")
        if not isinstance(self.run_scope, str) or not self.run_scope:
            raise ValueError("run scope is required")
        if not isinstance(self.task_id, str) or not self.task_id:
            raise ValueError("task id is required")
        if any(not isinstance(item, str) or not _DIGEST_RE.fullmatch(item)
               for item in self.parent_digests):
            raise ValueError("parent digests must be sha256 digests")
        if len(set(self.parent_digests)) != len(self.parent_digests):
            raise ValueError("parent digests must be unique")
        if not isinstance(self.provenance, Mapping):
            raise ValueError("provenance must be an object")
        try:
            json.dumps(self.provenance, sort_keys=True, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError("provenance must be finite JSON data") from error

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "digest": self.digest,
            "size": self.size,
            "media_type": self.media_type,
            "producer_run": self.producer_run,
            "run_scope": self.run_scope,
            "provenance": dict(self.provenance),
            "task_id": self.task_id,
            "step_id": self.task_id,
            "parent_digests": list(self.parent_digests),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> ArtifactRef:
        required = {"schema_version", "digest", "size", "media_type", "producer_run", "provenance"}
        allowed = required | {"run_scope", "task_id", "step_id", "parent_digests"}
        if not isinstance(value, Mapping) or not required.issubset(value) or set(value) - allowed:
            raise ValueError("invalid artifact reference fields")
        data = dict(value)
        data.setdefault("run_scope", data["producer_run"])
        if ("step_id" in data and "task_id" in data
                and data["step_id"] != data["task_id"]):
            raise ValueError("task_id and step_id must match")
        data.setdefault("task_id", data.get("step_id", "default"))
        data.pop("step_id", None)
        data["parent_digests"] = tuple(data.get("parent_digests", ()))
        return cls(**data)

    @property
    def step_id(self) -> str:
        """Return the producing orchestration step (legacy API name: task_id)."""
        return self.task_id


class FileArtifactStore:
    """Filesystem blob store with streaming verification and atomic publication."""

    def __init__(self, root: str | Path, *, max_artifact_bytes: int = 1 << 30,
                 max_run_bytes: int = 1 << 34) -> None:
        if max_artifact_bytes < 0 or max_run_bytes < 0:
            raise ValueError("max_artifact_bytes must be non-negative")
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.objects.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "index.sqlite3"
        self.max_artifact_bytes = max_artifact_bytes
        self.max_run_bytes = max_run_bytes
        self._quota_lock = threading.RLock()
        # The lock file coordinates independent FileArtifactStore instances and
        # processes that share this root, including index read/modify/write cycles.
        self._lock_path = self.root / ".store.lock"
        self._run_usage: dict[str, int] = {}
        self._run_digests: dict[str, set[str]] = {}
        with _exclusive_lock(self._lock_path), closing(self._connect()) as database:
            database.executescript(
                """
                CREATE TABLE IF NOT EXISTS artifacts (
                    digest TEXT PRIMARY KEY,
                    size INTEGER NOT NULL CHECK(size >= 0),
                    retained INTEGER NOT NULL DEFAULT 0 CHECK(retained IN (0, 1))
                );
                CREATE TABLE IF NOT EXISTS runs (
                    run_scope TEXT PRIMARY KEY,
                    active INTEGER NOT NULL DEFAULT 0 CHECK(active IN (0, 1))
                );
                CREATE TABLE IF NOT EXISTS artifact_references (
                    reference_id TEXT PRIMARY KEY,
                    digest TEXT NOT NULL REFERENCES artifacts(digest) ON DELETE CASCADE,
                    run_scope TEXT NOT NULL REFERENCES runs(run_scope),
                    producer_run TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    provenance_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS artifact_references_by_scope
                    ON artifact_references(run_scope, digest);
                CREATE INDEX IF NOT EXISTS artifact_references_by_digest
                    ON artifact_references(digest, run_scope, step_id);
                CREATE TABLE IF NOT EXISTS artifact_parents (
                    reference_id TEXT NOT NULL REFERENCES artifact_references(reference_id)
                        ON DELETE CASCADE,
                    parent_digest TEXT NOT NULL,
                    ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
                    PRIMARY KEY(reference_id, parent_digest),
                    UNIQUE(reference_id, ordinal)
                );
                """
            )
        self._migrate_legacy_index()

    def _path(self, digest: str) -> Path:
        if not _DIGEST_RE.fullmatch(digest):
            raise ValueError("invalid artifact digest")
        hex_digest = digest[7:]
        return self.objects / hex_digest[:2] / hex_digest[2:]

    def publish(
        self,
        source: BinaryIO | Iterable[bytes],
        *,
        media_type: str,
        producer_run: str,
        provenance: Mapping[str, Any],
        max_bytes: int | None = None,
        run_scope: str | None = None,
        task_id: str = "default",
        parent_digests: Iterable[str] = (),
    ) -> ArtifactRef:
        """Write a binary stream to a temporary file, then atomically install by digest."""
        limit = (
            self.max_artifact_bytes
            if max_bytes is None
            else min(max_bytes, self.max_artifact_bytes)
        )
        if limit < 0:
            raise ValueError("max_bytes must be non-negative")
        # Reject bad reference metadata before consuming input or leaving an unreferenced blob.
        scope = run_scope or producer_run
        parents = tuple(parent_digests)
        ArtifactRef("sha256:" + "0" * 64, 0, media_type, producer_run, scope, provenance,
                    task_id=task_id, parent_digests=parents)
        fd, temporary = tempfile.mkstemp(dir=self.root, prefix=".artifact-")
        digest = hashlib.sha256()
        size = 0
        try:
            with os.fdopen(fd, "wb") as output:
                chunks = _chunks(source)
                for chunk in chunks:
                    if not isinstance(chunk, bytes):
                        raise TypeError("artifact streams must yield bytes")
                    size += len(chunk)
                    if size > limit:
                        raise SizeLimitError("artifact exceeds configured size limit")
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            digest_id = "sha256:" + digest.hexdigest()
            reference = ArtifactRef(digest_id, size, media_type, producer_run, scope,
                                    dict(provenance), task_id=task_id,
                                    parent_digests=parents)
            target = self._path(digest_id)
            target.parent.mkdir(parents=True, exist_ok=True)
            with self._quota_lock, _exclusive_lock(self._lock_path):
                index = self._read_index()
                for parent in parents:
                    if parent == digest_id:
                        raise ValueError("artifact cannot be its own parent")
                    if parent not in index["artifacts"]:
                        raise ArtifactStoreError(f"parent artifact not found: {parent}")
                    if digest_id in self.lineage(parent)["paths"]:
                        raise ValueError("parent relationship would create a lineage cycle")
                # Calculate usage from durable indexed references so a restart or a
                # concurrent process cannot bypass the per-run byte allowance.
                run_digests = {
                    artifact_id for artifact_id, record in index["artifacts"].items()
                    if scope in record["run_scopes"]
                }
                prior_usage = sum(index["artifacts"][item]["size"] for item in run_digests)
                self._run_digests[scope] = run_digests
                self._run_usage[scope] = prior_usage
                manifest = self.root / "runs" / hashlib.sha256(scope.encode()).hexdigest()
                manifest.parent.mkdir(parents=True, exist_ok=True)
                already_recorded = digest_id in run_digests
                charge = 0 if already_recorded else size
                if prior_usage + charge > self.max_run_bytes:
                    raise QuotaExceededError("run artifact quota exceeded")
                installed = False
                try:
                    os.link(temporary, target)
                    installed = True
                except FileExistsError:
                    self._verify_file(target, digest_id, size)
                try:
                    _fsync_dir(target.parent)
                    self._record_metadata(reference)
                    if not already_recorded:
                        run_digests.add(digest_id)
                        self._run_usage[scope] = prior_usage + size
                        temporary_manifest = manifest.with_name(manifest.name + ".tmp")
                        manifest_text = "".join(item + "\n" for item in sorted(run_digests))
                        temporary_manifest.write_text(manifest_text)
                        with temporary_manifest.open("rb") as manifest_stream:
                            os.fsync(manifest_stream.fileno())
                        os.replace(temporary_manifest, manifest)
                        _fsync_dir(manifest.parent)
                    self._write_manifest(reference)
                except BaseException:
                    # If metadata publication failed, discard only a newly linked
                    # object; another process cannot have observed it while locked.
                    if installed:
                        try:
                            recorded = digest_id in self._read_index()["artifacts"]
                        except ArtifactStoreError:
                            recorded = True
                        if not recorded:
                            target.unlink(missing_ok=True)
                            _fsync_dir(target.parent)
                    raise
            return reference
        finally:
            Path(temporary).unlink(missing_ok=True)

    def open(self, reference: ArtifactRef, *, chunk_size: int = _CHUNK_SIZE,
             authorized_runs: Iterable[str] | None = None) -> Iterator[bytes]:
        """Yield bytes while checking length and digest when the iterator is exhausted."""
        if chunk_size < 1:
            raise ValueError("chunk_size must be positive")
        chunk_size = min(chunk_size, _CHUNK_SIZE)
        if authorized_runs is not None and reference.run_scope not in set(authorized_runs):
            raise UnauthorizedArtifactError("artifact run scope is not authorized")
        index = self._read_index()
        artifact = index["artifacts"].get(reference.digest)
        if artifact is None or reference.run_scope not in artifact["run_scopes"]:
            raise UnauthorizedArtifactError("artifact is not registered in its run scope")
        path = self._path(reference.digest)
        digest = hashlib.sha256()
        size = 0
        try:
            with path.open("rb") as stream:
                while True:
                    chunk = stream.read(chunk_size)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > self.max_artifact_bytes or size > reference.size:
                        raise IntegrityError("artifact size exceeds reference")
                    digest.update(chunk)
                    yield chunk
        except FileNotFoundError as error:
            raise ArtifactStoreError("artifact blob not found") from error
        if size != reference.size:
            raise IntegrityError("artifact length does not match reference")
        if "sha256:" + digest.hexdigest() != reference.digest:
            raise IntegrityError("artifact digest does not match reference")

    def read_range(self, reference: ArtifactRef, start: int, end: int | None = None,
                   *, authorized_runs: Iterable[str] | None = None) -> bytes:
        """Return [start:end) after verifying the complete referenced object."""
        stop = reference.size if end is None else end
        if (isinstance(start, bool) or not isinstance(start, int)
                or isinstance(stop, bool) or not isinstance(stop, int)
                or start < 0 or stop < start):
            raise ValueError("range must satisfy 0 <= start <= end")
        if stop > reference.size:
            raise ValueError("range end exceeds artifact size")
        offset = 0
        result = bytearray()
        for chunk in self.open(reference, authorized_runs=authorized_runs):
            chunk_end = offset + len(chunk)
            left, right = max(start, offset), min(stop, chunk_end)
            if left < right:
                result.extend(chunk[left - offset:right - offset])
            offset = chunk_end
        return bytes(result)

    def delete(self, digest: str) -> int:
        """Explicitly delete an artifact, including its references and metadata."""
        path = self._path(digest)
        with self._quota_lock, _exclusive_lock(self._lock_path):
            index = self._read_index()
            record = index["artifacts"].pop(digest, None)
            if record is None:
                raise ArtifactStoreError("artifact metadata not found")
            children = sorted({
                reference["digest"]
                for reference in index["references"]
                if digest in reference.get("parent_digests", ())
            })
            if children:
                index["artifacts"][digest] = record
                raise ArtifactStoreError(
                    f"artifact is referenced by child artifacts: {', '.join(children)}"
                )
            index["references"] = [
                item for item in index["references"] if item["digest"] != digest
            ]
            size = path.stat().st_size if path.exists() else 0
            self._write_index(index)
            path.unlink(missing_ok=True)
            for scope in record["run_scopes"]:
                run_manifest = self.root / "runs" / hashlib.sha256(scope.encode()).hexdigest()
                if run_manifest.exists():
                    remaining = [item for item in run_manifest.read_text().splitlines()
                                 if item != digest]
                    run_manifest.write_text("".join(item + "\n" for item in remaining))
                self._run_digests.get(scope, set()).discard(digest)
                self._run_usage.pop(scope, None)
            manifests = self.root / "manifests"
            if manifests.exists():
                for item in manifests.glob("*/*.json"):
                    try:
                        if json.loads(item.read_text()).get("digest") == digest:
                            item.unlink()
                    except (OSError, json.JSONDecodeError) as error:
                        raise IntegrityError("artifact manifest is unreadable") from error
            return size

    def inspect_orphans(self, references: Iterable[ArtifactRef] = ()) -> list[str]:
        """Return sorted stored digests absent from the supplied reference set."""
        referenced = {ref.digest[7:] for ref in references}
        present = {
            f"{path.parent.name}{path.name}"
            for path in self.objects.glob("[0-9a-f][0-9a-f]/*")
            if path.is_file()
        }
        return ["sha256:" + value for value in sorted(present - referenced)]

    def _write_manifest(self, reference: ArtifactRef) -> None:
        identity = hashlib.sha256(reference.run_scope.encode()).hexdigest()
        directory = self.root / "manifests" / identity
        directory.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(reference.to_dict(), sort_keys=True, separators=(",", ":"),
                             allow_nan=False)
        reference_id = hashlib.sha256(encoded.encode()).hexdigest()
        target = directory / f"{reference_id}.json"
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(json.dumps(reference.to_dict(), sort_keys=True,
                                        separators=(",", ":")))
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        _fsync_dir(directory)

    def inspect(self, digest: str) -> dict[str, Any]:
        """Return verified content metadata and all indexed run/step references."""
        metadata = next((item for item in self.list_artifacts()
                         if item["digest"] == digest), None)
        if metadata is None:
            raise ArtifactStoreError("artifact metadata not found")
        self.verify(digest)
        index = self._read_index()
        manifests = [dict(item) for item in index["references"]
                     if item["digest"] == digest]
        manifests.sort(key=lambda item: (item["run_scope"], item["producer_run"],
                                         item["task_id"], item["media_type"],
                                         json.dumps(item["provenance"], sort_keys=True)))
        return {"artifact": metadata, "manifests": manifests}

    def collection_plan(self) -> dict[str, Any]:
        """Plan deterministic collection while preserving active and pinned references."""
        index = self._read_index()
        protected_scopes = {scope for scope, state in index["runs"].items()
                            if state.get("active")}
        protected = {digest for digest, record in index["artifacts"].items()
                     if record.get("retained") or protected_scopes.intersection(
                         record["run_scopes"])}
        manifests = index["references"]
        protected.update(manifest["digest"] for manifest in manifests
                         if manifest["run_scope"] in protected_scopes)
        parents_by_digest: dict[str, set[str]] = {}
        for manifest in manifests:
            parents_by_digest.setdefault(manifest["digest"], set()).update(
                manifest.get("parent_digests", ()))
        pending = list(protected)
        while pending:
            for parent in parents_by_digest.get(pending.pop(), ()):
                if parent not in protected:
                    protected.add(parent)
                    pending.append(parent)
        removed = sorted(set(index["artifacts"]) - protected)
        return {"removed": removed,
                "reclaimed_bytes": sum(
                    self._path(item).stat().st_size for item in removed if self._path(item).exists()
                )}

    def lineage(self, digest: str) -> dict[str, Any]:
        """Return deterministic ancestry paths and reject malformed or cyclic lineage."""
        self._path(digest)
        index = self._read_index()
        if digest not in index["artifacts"]:
            raise ArtifactStoreError("artifact metadata not found")

        parents: dict[str, set[str]] = {item: set() for item in index["artifacts"]}
        references_by_digest: dict[str, list[dict[str, Any]]] = {}
        for reference in index["references"]:
            child = reference["digest"]
            if child not in parents:
                raise IntegrityError("artifact reference points to missing content metadata")
            references_by_digest.setdefault(child, []).append(reference)
            for parent in reference.get("parent_digests", ()):
                if not isinstance(parent, str) or not _DIGEST_RE.fullmatch(parent):
                    raise IntegrityError("artifact lineage contains a malformed parent digest")
                if parent not in parents:
                    raise IntegrityError(f"artifact lineage references missing parent {parent}")
                parents[child].add(parent)

        # Iterative depth-first traversal avoids recursion limits on long artifact chains.
        state: dict[str, int] = {}
        stack: list[tuple[str, bool]] = [(digest, False)]
        while stack:
            node, exiting = stack.pop()
            if exiting:
                state[node] = 2
                continue
            color = state.get(node, 0)
            if color == 1:
                raise IntegrityError("artifact lineage contains a cycle")
            if color == 2:
                continue
            state[node] = 1
            stack.append((node, True))
            for parent in reversed(sorted(parents[node])):
                if state.get(parent) == 1:
                    raise IntegrityError("artifact lineage contains a cycle")
                if state.get(parent, 0) == 0:
                    stack.append((parent, False))

        paths: dict[str, list[str]] = {}
        queue: list[tuple[str, list[str]]] = [(digest, [digest])]
        offset = 0
        while offset < len(queue):
            node, path = queue[offset]
            offset += 1
            for parent in sorted(parents[node]):
                if parent not in paths:
                    paths[parent] = [*path, parent]
                    queue.append((parent, paths[parent]))

        ancestors = []
        for ancestor in paths:
            record = index["artifacts"][ancestor]
            references = sorted(
                references_by_digest.get(ancestor, ()),
                key=lambda item: (item["run_scope"], item["producer_run"], item["task_id"],
                                  item["media_type"], item["reference_id"]),
            )
            ancestors.append({
                "digest": ancestor,
                "size": record["size"],
                "media_types": record["media_types"],
                "run_scopes": record["run_scopes"],
                "parents": sorted(parents[ancestor]),
                "references": references,
            })
        return {"start": digest, "artifacts": ancestors, "paths": paths}

    def audit(self) -> list[dict[str, Any]]:
        """Verify every stored object and return deterministic JSON-compatible records."""
        records = []
        for path in sorted(self.objects.glob("[0-9a-f][0-9a-f]/*")):
            if not path.is_file():
                continue
            digest_id = "sha256:" + path.parent.name + path.name
            size = path.stat().st_size
            self._verify_file(path, digest_id, size)
            records.append({"digest": digest_id, "size": size, "status": "ok"})
        return records

    def _connect(self) -> sqlite3.Connection:
        database = sqlite3.connect(self.index_path, timeout=30)
        database.row_factory = sqlite3.Row
        database.execute("PRAGMA foreign_keys = ON")
        return database

    def _migrate_legacy_index(self) -> None:
        """Import the previous JSON index and manifests once into SQLite."""
        legacy_path = self.root / "index.json"
        if not legacy_path.exists():
            return
        with _exclusive_lock(self._lock_path):
            try:
                with closing(self._connect()) as database:
                    count = database.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
                if count:
                    return
                legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
            except (OSError, sqlite3.DatabaseError, json.JSONDecodeError) as error:
                raise IntegrityError("legacy artifact metadata index is unreadable") from error
            if (not isinstance(legacy, dict) or legacy.get("schema_version") != 1
                    or not isinstance(legacy.get("artifacts"), dict)):
                raise IntegrityError("legacy artifact metadata index has an unsupported format")

            artifacts = {}
            for digest, record in legacy["artifacts"].items():
                try:
                    self._path(digest)
                    size = record["size"]
                    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                        raise ValueError("invalid legacy artifact size")
                    artifacts[digest] = {
                        "digest": digest,
                        "size": size,
                        "media_types": sorted(set(record.get("media_types", ()))),
                        "run_scopes": sorted(set(record.get("run_scopes", ()))),
                        "retained": bool(record.get("retained", False)),
                    }
                except (KeyError, TypeError, ValueError) as error:
                    raise IntegrityError("legacy artifact metadata is malformed") from error
            runs = {
                scope: {"active": bool(state.get("active", False))}
                for scope, state in legacy.get("runs", {}).items()
            }
            references = []
            manifests = self.root / "manifests"
            for path in sorted(manifests.glob("*/*.json")) if manifests.exists() else ():
                try:
                    reference = ArtifactRef.from_dict(json.loads(path.read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError, TypeError, ValueError) as error:
                    raise IntegrityError("legacy artifact manifest is malformed") from error
                record = artifacts.setdefault(
                    reference.digest,
                    {"digest": reference.digest, "size": reference.size, "media_types": [],
                     "run_scopes": [], "retained": False},
                )
                if record["size"] != reference.size:
                    raise IntegrityError("legacy artifact manifest size conflicts with index")
                record["media_types"] = sorted(set(record["media_types"]) | {reference.media_type})
                record["run_scopes"] = sorted(set(record["run_scopes"]) | {reference.run_scope})
                runs.setdefault(reference.run_scope, {"active": False})
                item = reference.to_dict()
                encoded = json.dumps(item, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False)
                item["reference_id"] = hashlib.sha256(encoded.encode()).hexdigest()
                references.append(item)
            self._write_index({"schema_version": 1, "artifacts": artifacts, "runs": runs,
                               "references": references})

    def _read_index(self) -> dict[str, Any]:
        """Materialize the normalized SQLite index in the internal compatibility shape."""
        try:
            with closing(self._connect()) as database, database:
                database.execute("BEGIN")
                artifact_rows = database.execute(
                    "SELECT digest, size, retained FROM artifacts ORDER BY digest"
                ).fetchall()
                run_rows = database.execute(
                    "SELECT run_scope, active FROM runs ORDER BY run_scope"
                ).fetchall()
                reference_rows = database.execute(
                    "SELECT reference_id, digest, run_scope, producer_run, step_id, "
                    "media_type, provenance_json FROM artifact_references "
                    "ORDER BY reference_id"
                ).fetchall()
                parent_rows = database.execute(
                    "SELECT reference_id, parent_digest FROM artifact_parents "
                    "ORDER BY reference_id, ordinal"
                ).fetchall()
        except sqlite3.DatabaseError as error:
            raise IntegrityError("artifact SQLite metadata index is unreadable") from error

        artifacts = {
            row["digest"]: {
                "digest": row["digest"], "size": row["size"], "media_types": [],
                "run_scopes": [], "retained": bool(row["retained"]),
            }
            for row in artifact_rows
        }
        runs = {row["run_scope"]: {"active": bool(row["active"])} for row in run_rows}
        references: list[dict[str, Any]] = []
        reference_by_id: dict[str, dict[str, Any]] = {}
        for row in reference_rows:
            try:
                provenance = json.loads(row["provenance_json"])
                reference = ArtifactRef(
                    digest=row["digest"],
                    size=artifacts[row["digest"]]["size"],
                    media_type=row["media_type"],
                    producer_run=row["producer_run"],
                    run_scope=row["run_scope"],
                    provenance=provenance,
                    task_id=row["step_id"],
                ).to_dict()
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
                raise IntegrityError("artifact reference metadata is malformed") from error
            reference["reference_id"] = row["reference_id"]
            references.append(reference)
            reference_by_id[row["reference_id"]] = reference
            record = artifacts[row["digest"]]
            record["media_types"].append(row["media_type"])
            record["run_scopes"].append(row["run_scope"])

        for reference in references:
            reference["parent_digests"] = []
        for row in parent_rows:
            reference = reference_by_id.get(row["reference_id"])
            if reference is None:
                raise IntegrityError("artifact parent relationship has no reference")
            reference["parent_digests"].append(row["parent_digest"])
        for record in artifacts.values():
            record["media_types"] = sorted(set(record["media_types"]))
            record["run_scopes"] = sorted(set(record["run_scopes"]))
        return {"schema_version": 1, "artifacts": artifacts, "runs": runs,
                "references": references}

    def _write_index(self, value: dict[str, Any]) -> None:
        """Replace index contents in one SQLite transaction."""
        try:
            with closing(self._connect()) as database, database:
                database.execute("DELETE FROM artifact_parents")
                database.execute("DELETE FROM artifact_references")
                database.execute("DELETE FROM artifacts")
                database.execute("DELETE FROM runs")
                database.executemany(
                    "INSERT INTO artifacts(digest, size, retained) VALUES (?, ?, ?)",
                    [(digest, record["size"], int(bool(record.get("retained"))))
                     for digest, record in sorted(value["artifacts"].items())],
                )
                database.executemany(
                    "INSERT INTO runs(run_scope, active) VALUES (?, ?)",
                    [(scope, int(bool(record.get("active"))))
                     for scope, record in sorted(value["runs"].items())],
                )
                references = sorted(value.get("references", []),
                                    key=lambda item: item["reference_id"])
                database.executemany(
                    "INSERT INTO artifact_references(reference_id, digest, run_scope, "
                    "producer_run, step_id, media_type, provenance_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(item["reference_id"], item["digest"], item["run_scope"],
                      item["producer_run"], item.get("task_id", "default"),
                      item["media_type"], json.dumps(item["provenance"], sort_keys=True,
                                                       separators=(",", ":"), allow_nan=False))
                     for item in references],
                )
                database.executemany(
                    "INSERT INTO artifact_parents(reference_id, parent_digest, ordinal) "
                    "VALUES (?, ?, ?)",
                    [(item["reference_id"], parent, ordinal)
                     for item in references
                     for ordinal, parent in enumerate(item.get("parent_digests", ()))],
                )
        except (sqlite3.DatabaseError, KeyError, TypeError, ValueError) as error:
            raise IntegrityError("could not update artifact SQLite metadata index") from error
        _fsync_dir(self.root)

    def _record_metadata(self, reference: ArtifactRef) -> None:
        index = self._read_index()
        digest = reference.digest
        record = index["artifacts"].setdefault(
            digest,
            {"digest": digest, "size": reference.size, "media_types": [],
             "run_scopes": [], "retained": False},
        )
        if record["size"] != reference.size:
            raise IntegrityError("metadata size conflicts with stored artifact")
        record["media_types"] = sorted(set(record["media_types"]) | {reference.media_type})
        record["run_scopes"] = sorted(set(record["run_scopes"]) | {reference.run_scope})
        index["runs"].setdefault(reference.run_scope, {"active": False})
        encoded = json.dumps(reference.to_dict(), sort_keys=True, separators=(",", ":"),
                             allow_nan=False)
        reference_id = hashlib.sha256(encoded.encode()).hexdigest()
        if not any(item["reference_id"] == reference_id for item in index["references"]):
            item = reference.to_dict()
            item["reference_id"] = reference_id
            index["references"].append(item)
        self._write_index(index)

    def list_artifacts(self) -> list[dict[str, Any]]:
        """Return indexed artifact metadata in digest order."""
        index = self._read_index()
        return [index["artifacts"][key] for key in sorted(index["artifacts"])]

    def set_retained(self, digest: str, retained: bool = True) -> None:
        """Set an explicit retention pin for an artifact."""
        with _exclusive_lock(self._lock_path):
            index = self._read_index()
            try:
                index["artifacts"][digest]["retained"] = bool(retained)
            except KeyError as error:
                raise ArtifactStoreError("artifact metadata not found") from error
            self._write_index(index)

    def set_run_active(self, run_scope: str, active: bool) -> None:
        """Mark a run as active so its artifacts survive collection."""
        if not run_scope:
            raise ValueError("run_scope is required")
        with _exclusive_lock(self._lock_path):
            index = self._read_index()
            index["runs"].setdefault(run_scope, {})["active"] = bool(active)
            self._write_index(index)

    def verify(self, digest: str | None = None) -> list[dict[str, Any]]:
        """Verify one artifact or all indexed and on-disk objects."""
        if digest is not None:
            path = self._path(digest)
            size = path.stat().st_size
            self._verify_file(path, digest, size)
            return [{"digest": digest, "size": size, "status": "ok"}]
        return self.audit()

    def garbage_collect(self) -> dict[str, Any]:
        """Remove unpinned artifacts outside active runs and report reclaimed bytes."""
        with self._quota_lock, _exclusive_lock(self._lock_path):
            index = self._read_index()
            plan = self.collection_plan()
            removable = set(plan["removed"])
            removed = []
            reclaimed = 0
            for digest, record in sorted(index["artifacts"].items()):
                if digest not in removable:
                    continue
                path = self._path(digest)
                try:
                    size = path.stat().st_size
                except FileNotFoundError:
                    size = 0
                path.unlink(missing_ok=True)
                for scope in record["run_scopes"]:
                    manifest = self.root / "runs" / hashlib.sha256(scope.encode()).hexdigest()
                    if manifest.exists():
                        remaining = [item for item in manifest.read_text().splitlines()
                                     if item != digest]
                        temporary_manifest = manifest.with_name(manifest.name + ".tmp")
                        temporary_manifest.write_text("".join(item + "\n" for item in remaining))
                        os.replace(temporary_manifest, manifest)
                    self._run_digests.get(scope, set()).discard(digest)
                    self._run_usage.pop(scope, None)
                manifests_dir = self.root / "manifests"
                if manifests_dir.exists():
                    for manifest in manifests_dir.glob("*/*.json"):
                        try:
                            if json.loads(manifest.read_text()).get("digest") == digest:
                                manifest.unlink()
                        except (OSError, json.JSONDecodeError) as error:
                            raise IntegrityError("artifact manifest is unreadable") from error
                reclaimed += size
                removed.append(digest)
                del index["artifacts"][digest]
            removed_set = set(removed)
            index["references"] = [
                item for item in index["references"] if item["digest"] not in removed_set
            ]
            self._write_index(index)
            return {"removed": removed, "reclaimed_bytes": reclaimed}

    def _verify_file(self, path: Path, expected_digest: str, expected_size: int) -> None:
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as stream:
            while chunk := stream.read(_CHUNK_SIZE):
                size += len(chunk)
                if size > self.max_artifact_bytes:
                    raise IntegrityError("existing artifact exceeds configured size limit")
                digest.update(chunk)
        if size != expected_size or "sha256:" + digest.hexdigest() != expected_digest:
            raise IntegrityError("content-address collision or corrupt existing blob")


class ArtifactRunContext:
    """Run identity adapter that resolves inputs and records published references."""

    def __init__(
        self,
        store: FileArtifactStore,
        run_id: str,
        *,
        event_sink: Any = None,
        input_references: Mapping[str, ArtifactRef] | None = None,
    ) -> None:
        if not run_id:
            raise ValueError("run_id is required")
        self.store = store
        self.run_id = run_id
        self.event_sink = event_sink
        self.input_references = dict(input_references or {})
        self.outputs: list[ArtifactRef] = []

    def resolve(self, name: str) -> Iterator[bytes]:
        try:
            reference = self.input_references[name]
        except KeyError as error:
            raise KeyError(f"unknown artifact input: {name}") from error
        return self.store.open(reference)

    def publish(
        self,
        source: BinaryIO | Iterable[bytes],
        *,
        media_type: str,
        provenance: Mapping[str, Any],
        max_bytes: int | None = None,
    ) -> ArtifactRef:
        stable_provenance = {**provenance, "producer_run": self.run_id}
        reference = self.store.publish(
            source,
            media_type=media_type,
            producer_run=self.run_id,
            provenance=stable_provenance,
            max_bytes=max_bytes,
        )
        self.outputs.append(reference)
        if self.event_sink is not None:
            event = {
                "run_id": self.run_id,
                "kind": "artifact.created",
                "timestamp": time.time(),
                "payload": {
                    "artifact_id": reference.digest,
                    "artifact_ref": reference.to_dict(),
                },
            }
            if callable(self.event_sink):
                self.event_sink(event)
            else:
                self.event_sink.append(event)
        return reference


def _chunks(source: BinaryIO | Iterable[bytes]) -> Iterator[bytes]:
    if hasattr(source, "read"):
        stream = source  # type: ignore[assignment]
        while chunk := stream.read(_CHUNK_SIZE):
            yield chunk
    else:
        yield from source


def _fsync_dir(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class _exclusive_lock:
    """Small cross-process advisory lock for metadata transactions."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.stream: BinaryIO | None = None

    def __enter__(self) -> None:
        import fcntl

        self.stream = self.path.open("a+b")
        fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX)

    def __exit__(self, *_: object) -> None:
        import fcntl

        assert self.stream is not None
        fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
        self.stream.close()
