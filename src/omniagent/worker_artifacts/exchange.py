"""Worker-facing validated manifests and bounded artifact transfers."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, BinaryIO

from omniagent.artifact_store import ArtifactRef, FileArtifactStore

MANIFEST_VERSION = 1


@dataclass(frozen=True)
class ArtifactManifest:
    """Versioned portable identity and provenance for one immutable blob."""

    digest: str
    byte_length: int
    media_type: str
    producer_run: str
    run_scope: str
    provenance: Mapping[str, Any]
    provenance_links: tuple[str, ...] = ()
    schema_version: int = MANIFEST_VERSION

    def __post_init__(self) -> None:
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != MANIFEST_VERSION
        ):
            raise ValueError("unsupported artifact manifest schema version")
        if isinstance(self.byte_length, bool) or not isinstance(self.byte_length, int):
            raise ValueError("byte_length must be a non-negative integer")
        if self.byte_length < 0:
            raise ValueError("byte_length must be a non-negative integer")
        reference = self.to_reference()
        if not isinstance(self.provenance_links, tuple) or any(
            not isinstance(link, str) or not link for link in self.provenance_links
        ):
            raise ValueError("provenance_links must contain non-empty strings")
        if len(set(self.provenance_links)) != len(self.provenance_links):
            raise ValueError("duplicate provenance link")
        json.dumps(reference.to_dict(), sort_keys=True, allow_nan=False)

    def to_reference(self) -> ArtifactRef:
        return ArtifactRef(
            digest=self.digest,
            size=self.byte_length,
            media_type=self.media_type,
            producer_run=self.producer_run,
            run_scope=self.run_scope,
            provenance=self.provenance,
        )

    @classmethod
    def from_reference(
        cls, reference: ArtifactRef, *, provenance_links: Iterable[str] = ()
    ) -> ArtifactManifest:
        return cls(
            digest=reference.digest,
            byte_length=reference.size,
            media_type=reference.media_type,
            producer_run=reference.producer_run,
            run_scope=reference.run_scope,
            provenance=reference.provenance,
            provenance_links=tuple(provenance_links),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "digest": self.digest,
            "byte_length": self.byte_length,
            "media_type": self.media_type,
            "producer_run": self.producer_run,
            "run_scope": self.run_scope,
            "provenance": dict(self.provenance),
            "provenance_links": list(self.provenance_links),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> ArtifactManifest:
        required = {
            "schema_version",
            "digest",
            "byte_length",
            "media_type",
            "producer_run",
            "run_scope",
            "provenance",
            "provenance_links",
        }
        if not isinstance(value, Mapping) or set(value) != required:
            raise ValueError("invalid artifact manifest fields")
        data = dict(value)
        if not isinstance(data["provenance_links"], list):
            raise ValueError("provenance_links must be a JSON array")
        data["provenance_links"] = tuple(data["provenance_links"])
        return cls(**data)


class TransferBudget:
    """Aggregate byte allowance shared across a worker's artifact fetches."""

    def __init__(self, max_bytes: int) -> None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0:
            raise ValueError("max_bytes must be a non-negative integer")
        self.max_bytes = max_bytes
        self.transferred = 0

    def charge(self, byte_count: int) -> None:
        if self.transferred + byte_count > self.max_bytes:
            raise ValueError("aggregate artifact transfer budget exceeded")
        self.transferred += byte_count


class WorkerArtifactExchange:
    """Worker API for publishing references and validating bounded fetches."""

    def __init__(
        self,
        store: FileArtifactStore,
        *,
        max_transfer_bytes: int = 1 << 30,
        authorized_runs: Iterable[str] | None = None,
    ) -> None:
        if (
            isinstance(max_transfer_bytes, bool)
            or not isinstance(max_transfer_bytes, int)
            or max_transfer_bytes < 0
        ):
            raise ValueError("max_transfer_bytes must be non-negative")
        self.store = store
        self.max_transfer_bytes = max_transfer_bytes
        self.authorized_runs = None if authorized_runs is None else frozenset(authorized_runs)

    def publish(
        self,
        source: BinaryIO | Iterable[bytes],
        *,
        media_type: str,
        producer_run: str,
        provenance: Mapping[str, Any],
        provenance_links: Iterable[str] = (),
        max_artifact_bytes: int | None = None,
        run_scope: str | None = None,
    ) -> ArtifactManifest:
        reference = self.store.publish(
            source,
            media_type=media_type,
            producer_run=producer_run,
            provenance=provenance,
            max_bytes=max_artifact_bytes,
            run_scope=run_scope,
        )
        return ArtifactManifest.from_reference(reference, provenance_links=provenance_links)

    def fetch(
        self,
        manifest: ArtifactManifest,
        *,
        budget: TransferBudget | None = None,
        max_artifact_bytes: int | None = None,
        chunk_size: int = 1024 * 1024,
    ) -> Iterator[bytes]:
        if (
            ArtifactManifest.from_reference(
                manifest.to_reference(), provenance_links=manifest.provenance_links
            )
            != manifest
        ):
            raise ValueError("artifact manifest identity mismatch")
        limit = (
            self.max_transfer_bytes
            if max_artifact_bytes is None
            else min(max_artifact_bytes, self.max_transfer_bytes)
        )
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("max_artifact_bytes must be non-negative")
        if manifest.byte_length > limit:
            raise ValueError("artifact transfer budget exceeded")
        transfer_budget = budget or TransferBudget(self.max_transfer_bytes)
        if transfer_budget.transferred + manifest.byte_length > transfer_budget.max_bytes:
            raise ValueError("aggregate artifact transfer budget exceeded")
        reference = manifest.to_reference()
        chunks = self.store.open(
            reference, chunk_size=chunk_size, authorized_runs=self.authorized_runs
        )

        def bounded() -> Iterator[bytes]:
            transferred = 0
            for chunk in chunks:
                transferred += len(chunk)
                if transferred > limit:
                    raise ValueError("artifact transfer budget exceeded")
                transfer_budget.charge(len(chunk))
                yield chunk

        return bounded()

    def verify(self, manifest: ArtifactManifest) -> int:
        return sum(len(chunk) for chunk in self.fetch(manifest))
