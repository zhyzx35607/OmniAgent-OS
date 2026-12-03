"""Versioned manifests and explainable planner results."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

MANIFEST_SCHEMA_VERSION = 1
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DETERMINISM = frozenset({"deterministic", "nondeterministic", "side_effecting"})


def canonical_json(value: Any) -> str:
    """Encode finite JSON data with stable key and number formatting."""
    _validate_json(value, "value")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def canonical_digest(value: Any) -> str:
    """SHA-256 digest of canonical JSON data."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _validate_json(value: Any, path: str) -> None:
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if math.isfinite(value):
            return
        raise ValueError(f"{path} contains a non-finite number")
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _validate_json(item, f"{path}[{index}]")
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} contains a non-string key")
            _validate_json(item, f"{path}.{key}")
        return
    raise ValueError(f"{path} is not finite JSON data")


def _name(name: str, value: Any) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _digest(name: str, value: Any) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


def _artifact_map(name: str, value: Any, *, nullable: bool = False) -> dict[str, str] | None:
    if value is None and nullable:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object" + (" or null" if nullable else ""))
    result: dict[str, str] = {}
    for artifact_id, digest in value.items():
        _name(f"{name} artifact id", artifact_id)
        _digest(f"{name}[{artifact_id!r}]", digest)
        result[artifact_id] = digest
    return dict(sorted(result.items()))


@dataclass(frozen=True, slots=True)
class StepManifest:
    """Completed-step evidence sufficient to decide whether outputs can be reused."""

    step_id: str
    input_digest: str
    read_set: dict[str, str] | None
    output_artifacts: dict[str, str]
    tool_identity: str
    policy_fingerprint: str
    determinism: str
    replay_contract: str | None = None
    schema_version: int = MANIFEST_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if (isinstance(self.schema_version, bool) or not isinstance(self.schema_version, int)
                or self.schema_version != MANIFEST_SCHEMA_VERSION):
            raise ValueError(f"unsupported manifest schema version: {self.schema_version}")
        _name("step_id", self.step_id)
        _digest("input_digest", self.input_digest)
        _name("tool_identity", self.tool_identity)
        _digest("policy_fingerprint", self.policy_fingerprint)
        if self.determinism not in _DETERMINISM:
            raise ValueError(f"determinism must be one of {sorted(_DETERMINISM)}")
        if self.replay_contract is not None:
            _name("replay_contract", self.replay_contract)
        reads = _artifact_map("read_set", self.read_set, nullable=True)
        outputs = _artifact_map("output_artifacts", self.output_artifacts)
        object.__setattr__(self, "read_set", reads)
        object.__setattr__(self, "output_artifacts", outputs)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any] | StepManifest) -> StepManifest:
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise ValueError("step manifest must be an object")
        fields = {
            "schema_version", "step_id", "input_digest", "read_set", "output_artifacts",
            "tool_identity", "policy_fingerprint", "determinism", "replay_contract",
        }
        if fields - value.keys() or value.keys() - fields:
            raise ValueError("step manifest has missing or unknown fields")
        return cls(**value)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "step_id": self.step_id,
            "input_digest": self.input_digest,
            "read_set": None if self.read_set is None else dict(self.read_set),
            "output_artifacts": dict(self.output_artifacts),
            "tool_identity": self.tool_identity,
            "policy_fingerprint": self.policy_fingerprint,
            "determinism": self.determinism,
            "replay_contract": self.replay_contract,
        }


@dataclass(frozen=True, slots=True)
class Plan:
    """Stable, JSON-compatible reexecution plan with its invalidation explanation."""

    topological_order: tuple[str, ...]
    direct_changes: dict[str, tuple[str, ...]]
    invalidation_reasons: dict[str, tuple[str, ...]]
    invalidation_frontier: tuple[str, ...]
    invalidated_steps: tuple[str, ...]
    reexecute_steps: tuple[str, ...]
    reusable_steps: tuple[str, ...]
    diagnostics: tuple[dict[str, Any], ...] = ()

    @property
    def valid(self) -> bool:
        fatal = {"dependency_cycle", "duplicate_step", "duplicate_artifact"}
        return not any(
            item["code"] in fatal
            or (item["code"] == "missing_artifact" and item.get("kind") == "read")
            for item in self.diagnostics
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "valid": self.valid,
            "topological_order": list(self.topological_order),
            "direct_changes": {
                key: list(value) for key, value in sorted(self.direct_changes.items())
            },
            "invalidation_reasons": {
                key: list(value) for key, value in sorted(self.invalidation_reasons.items())
            },
            "invalidation_frontier": list(self.invalidation_frontier),
            "invalidated_steps": list(self.invalidated_steps),
            "reexecute_steps": list(self.reexecute_steps),
            "reusable_steps": list(self.reusable_steps),
            "diagnostics": [dict(item) for item in self.diagnostics],
        }
