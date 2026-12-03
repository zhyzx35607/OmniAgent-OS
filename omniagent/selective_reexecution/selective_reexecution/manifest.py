"""Versioned manifests for completed deterministic agent steps."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

MANIFEST_VERSION = 1
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_DETERMINISM = frozenset({"deterministic", "nondeterministic", "side_effecting"})


def canonical_json(value: Any) -> str:
    """Serialize JSON values with stable key ordering and no non-finite numbers."""
    _validate_json(value, "value")
    return json.dumps(
        _plain_json(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def _plain_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in value]
    return value


def _validate_json(value: Any, path: str) -> None:
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} contains a non-finite number")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _validate_json(item, f"{path}[{index}]")
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} contains a non-string object key")
            _validate_json(item, f"{path}.{key}")
        return
    raise ValueError(f"{path} contains a value that cannot be encoded as JSON")


def digest_json(value: Any) -> str:
    """Return the SHA-256 digest of a canonical JSON value."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _validate_digest(value: str, label: str) -> None:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase SHA-256 hex digest")


def _digest_map(value: Mapping[str, str], label: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be an object mapping artifact keys to digests")
    result = {}
    for key, digest in value.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"{label} keys must be non-empty strings")
        _validate_digest(digest, f"{label}[{key!r}]")
        result[key] = digest
    return dict(sorted(result.items()))


@dataclass(frozen=True, slots=True)
class StepManifest:
    """A completed step's canonical inputs, dependencies, outputs, and execution identity."""

    step_id: str
    inputs: Any
    reads: Mapping[str, str]
    outputs: Mapping[str, str]
    tool_name: str
    tool_version: str
    policy_fingerprint: str
    determinism: str
    reads_declared: bool = True
    replay_contract: str | None = None
    schema_version: int = MANIFEST_VERSION
    input_digest: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.step_id, str) or not self.step_id.strip():
            raise ValueError("step_id must be a non-empty string")
        if isinstance(self.schema_version, bool) or self.schema_version != MANIFEST_VERSION:
            raise ValueError(f"unsupported manifest schema version {self.schema_version}")
        for name in ("tool_name", "tool_version", "policy_fingerprint"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if self.determinism not in _DETERMINISM:
            raise ValueError(f"unsupported determinism classification {self.determinism!r}")
        if not isinstance(self.reads_declared, bool):
            raise ValueError("reads_declared must be a boolean")
        if self.replay_contract is not None and (
            not isinstance(self.replay_contract, str) or not self.replay_contract.strip()
        ):
            raise ValueError("replay_contract must be a non-empty string or null")
        object.__setattr__(self, "reads", _digest_map(self.reads, "reads"))
        object.__setattr__(self, "outputs", _digest_map(self.outputs, "outputs"))
        if self.inputs is not None:
            object.__setattr__(self, "inputs", deepcopy(self.inputs))
            calculated = digest_json(self.inputs)
            if self.input_digest is None:
                object.__setattr__(self, "input_digest", calculated)
            elif self.input_digest != calculated:
                raise ValueError("input_digest does not match canonical inputs")
        elif self.input_digest is None:
            raise ValueError("input_digest is required when canonical inputs are unavailable")
        _validate_digest(self.input_digest, "input_digest")

    @classmethod
    def create(
        cls,
        *,
        step_id: str,
        inputs: Any,
        reads: Mapping[str, str] | None = None,
        outputs: Mapping[str, str] | None = None,
        tool_name: str = "unknown",
        tool_version: str = "unknown",
        policy_fingerprint: str = "unknown",
        determinism: str = "deterministic",
        reads_declared: bool = True,
        replay_contract: str | None = None,
    ) -> StepManifest:
        return cls(
            step_id=step_id,
            inputs=inputs,
            input_digest=digest_json(inputs),
            reads=reads or {},
            outputs=outputs or {},
            tool_name=tool_name,
            tool_version=tool_version,
            policy_fingerprint=policy_fingerprint,
            determinism=determinism,
            reads_declared=reads_declared,
            replay_contract=replay_contract,
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> StepManifest:
        required = {
            "schema_version",
            "step_id",
            "input_digest",
            "reads",
            "outputs",
            "tool_name",
            "tool_version",
            "policy_fingerprint",
            "determinism",
        }
        optional = {"inputs", "reads_declared", "replay_contract"}
        if (
            not isinstance(value, Mapping)
            or not required <= value.keys()
            or value.keys() - required - optional
        ):
            raise ValueError("invalid step manifest fields")
        return cls(
            schema_version=value["schema_version"],
            step_id=value["step_id"],
            input_digest=value["input_digest"],
            inputs=value.get("inputs"),
            reads=value["reads"],
            outputs=value["outputs"],
            tool_name=value["tool_name"],
            tool_version=value["tool_version"],
            policy_fingerprint=value["policy_fingerprint"],
            determinism=value["determinism"],
            reads_declared=value.get("reads_declared", False),
            replay_contract=value.get("replay_contract"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "step_id": self.step_id,
            "input_digest": self.input_digest,
            "inputs": self.inputs,
            "reads": dict(self.reads),
            "outputs": dict(self.outputs),
            "tool_name": self.tool_name,
            "tool_version": self.tool_version,
            "policy_fingerprint": self.policy_fingerprint,
            "determinism": self.determinism,
            "reads_declared": self.reads_declared,
            "replay_contract": self.replay_contract,
        }
