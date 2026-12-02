"""Atomic content-addressed checkpoint storage with commit markers."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .model import MAX_CHECKPOINT_BYTES, RunCheckpoint, canonical_json, checkpoint_digest


class CheckpointStore:
    def __init__(self, root: str | Path, *, max_payload_bytes: int = MAX_CHECKPOINT_BYTES):
        if max_payload_bytes < 1:
            raise ValueError("max_payload_bytes must be positive")
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_payload_bytes = max_payload_bytes

    def put(self, checkpoint: RunCheckpoint) -> str:
        payload = canonical_json(checkpoint.to_dict())
        if len(payload) > self.max_payload_bytes:
            raise ValueError("checkpoint exceeds maximum payload size")
        digest = checkpoint_digest(payload)
        data, marker = self.root / f"{digest}.json", self.root / f"{digest}.commit"
        self._write(data, payload)
        self._write(marker, digest.encode("ascii"))
        directory = os.open(self.root, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return digest

    def get(self, digest: str) -> RunCheckpoint:
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("invalid checkpoint digest")
        try:
            marker = (self.root / f"{digest}.commit").read_text(encoding="ascii")
            payload = (self.root / f"{digest}.json").read_bytes()
        except OSError as error:
            raise ValueError("checkpoint missing or uncommitted") from error
        if marker != digest:
            raise ValueError("checkpoint commit marker mismatch")
        if len(payload) > self.max_payload_bytes:
            raise ValueError("checkpoint exceeds maximum payload size")
        if checkpoint_digest(payload) != digest:
            raise ValueError("checkpoint integrity digest mismatch")
        try:
            document = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("invalid checkpoint JSON") from error
        return RunCheckpoint.from_dict(document)

    def _write(self, destination: Path, payload: bytes) -> None:
        fd, temporary = tempfile.mkstemp(dir=self.root, prefix=".checkpoint-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
