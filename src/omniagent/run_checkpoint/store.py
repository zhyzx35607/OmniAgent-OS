"""Atomic local checkpoint publication and integrity verification."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .model import MAX_DOCUMENT_BYTES, Checkpoint, canonical_json


class CheckpointStore:
    def __init__(self, root: str | Path, *, max_payload_bytes: int = MAX_DOCUMENT_BYTES):
        if max_payload_bytes < 1:
            raise ValueError("max_payload_bytes must be positive")
        self.root = Path(root)
        self.max_payload_bytes = max_payload_bytes
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, checkpoint: Checkpoint) -> str:
        checkpoint.validate()
        payload = canonical_json(checkpoint.to_dict())
        if len(payload) > self.max_payload_bytes:
            raise ValueError("checkpoint exceeds maximum payload size")
        digest = hashlib.sha256(payload).hexdigest()
        target = self.root / f"{digest}.json"
        marker = self.root / f"{digest}.commit"
        if target.exists() and marker.exists():
            self.get(digest)
            return digest
        self._atomic_write(target, payload, ".checkpoint-")
        self._atomic_write(marker, (digest + "\n").encode("ascii"), ".commit-")
        self._fsync_directory()
        return digest

    def get(self, digest: str) -> Checkpoint:
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ValueError("checkpoint digest must be lowercase SHA-256")
        target = self.root / f"{digest}.json"
        marker = self.root / f"{digest}.commit"
        try:
            committed_digest = marker.read_text(encoding="ascii").strip()
            payload = target.read_bytes()
        except FileNotFoundError as error:
            raise ValueError("checkpoint is missing or has no commit marker") from error
        if committed_digest != digest:
            raise ValueError("checkpoint commit marker is invalid")
        if len(payload) > self.max_payload_bytes:
            raise ValueError("checkpoint exceeds maximum payload size")
        if hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError("checkpoint integrity digest mismatch")
        try:
            document: Any = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("checkpoint payload is invalid JSON") from error
        return Checkpoint.from_dict(document)

    def inspect(self, digest: str) -> dict[str, Any]:
        checkpoint = self.get(digest)
        return {"digest": digest, "checkpoint": checkpoint.to_dict(), "valid": True}

    def _atomic_write(self, destination: Path, payload: bytes, prefix: str) -> None:
        descriptor, temporary = tempfile.mkstemp(dir=self.root, prefix=prefix)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _fsync_directory(self) -> None:
        descriptor = os.open(self.root, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
