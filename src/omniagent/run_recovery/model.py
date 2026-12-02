"""Versioned checkpoint schema for committed run steps."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any

SCHEMA_VERSION = 1
MAX_CHECKPOINT_BYTES = 4 * 1024 * 1024


def canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("checkpoint values must be finite JSON") from error


@dataclass(frozen=True)
class Step:
    step_id: str
    fingerprint: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class RunCheckpoint:
    run_id: str
    graph_fingerprint: str
    steps: tuple[Step, ...]
    completed_steps: tuple[str, ...] = ()
    state: dict[str, Any] | None = None
    artifacts: tuple[str, ...] = ()
    committed_at: float = 0
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": self.schema_version, "run_id": self.run_id,
                "graph_fingerprint": self.graph_fingerprint,
                "steps": [step.to_dict() for step in self.steps],
                "completed_steps": list(self.completed_steps), "state": self.state or {},
                "artifacts": list(self.artifacts), "committed_at": self.committed_at}

    @classmethod
    def from_dict(cls, value: Any) -> RunCheckpoint:
        fields = {"schema_version", "run_id", "graph_fingerprint", "steps",
                  "completed_steps", "state", "artifacts", "committed_at"}
        if not isinstance(value, dict) or set(value) != fields:
            raise ValueError("invalid checkpoint fields")
        if value["schema_version"] != SCHEMA_VERSION:
            raise ValueError("incompatible checkpoint schema version")
        if not isinstance(value["run_id"], str) or not value["run_id"]:
            raise ValueError("run_id must be non-empty")
        if not isinstance(value["graph_fingerprint"], str) or not value["graph_fingerprint"]:
            raise ValueError("graph_fingerprint must be non-empty")
        if not isinstance(value["steps"], list) or not isinstance(value["completed_steps"], list):
            raise ValueError("steps and completed_steps must be lists")
        steps = []
        for raw in value["steps"]:
            if (not isinstance(raw, dict) or set(raw) != {"step_id", "fingerprint"}
                    or not all(isinstance(raw[key], str) and raw[key]
                               for key in ("step_id", "fingerprint"))):
                raise ValueError("invalid step definition")
            steps.append(Step(**raw))
        ids = [step.step_id for step in steps]
        completed = value["completed_steps"]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("steps must have unique ids")
        if (not all(isinstance(item, str) for item in completed)
                or len(completed) != len(set(completed))
                or completed != ids[:len(completed)]):
            raise ValueError("completed_steps must be a contiguous prefix")
        state, artifacts = value["state"], value["artifacts"]
        if not isinstance(state, dict) or not isinstance(artifacts, list) or not all(
            isinstance(item, str) and item for item in artifacts
        ):
            raise ValueError("invalid checkpoint state or artifact references")
        at = value["committed_at"]
        if isinstance(at, bool) or not isinstance(at, (int, float)) or at < 0:
            raise ValueError("committed_at must be non-negative")
        canonical_json(value)
        return cls(value["run_id"], value["graph_fingerprint"], tuple(steps),
                   tuple(completed), state, tuple(artifacts), float(at), value["schema_version"])


def checkpoint_digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()
