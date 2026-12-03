"""Full-reexecution reference for checking selective plans."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .workflow import execute_value


def _value(record: Any, name: str) -> Any:
    if isinstance(record, Mapping):
        return record[name]
    return getattr(record, name)


def full_reexecution_oracle(
    manifests: Sequence[Any],
    *,
    current_inputs: Mapping[str, Any] | None = None,
    tool_versions: Mapping[str, str] | None = None,
    policy_fingerprints: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Recompute every step in manifest order without consulting a plan or cache."""
    current_inputs = current_inputs or {}
    tool_versions = tool_versions or {}
    policy_fingerprints = policy_fingerprints or {}
    artifacts: dict[str, str] = {}

    for manifest in manifests:
        step_id = _value(manifest, "step_id")
        inputs = current_inputs.get(step_id, _value(manifest, "inputs"))
        reads = _value(manifest, "reads")
        resolved_reads = {key: artifacts[key] for key in sorted(reads)}
        tool_name = _value(manifest, "tool_name")
        version = tool_versions.get(tool_name, _value(manifest, "tool_version"))
        policy = policy_fingerprints.get(
            step_id,
            policy_fingerprints.get(
                _value(manifest, "policy_fingerprint"), _value(manifest, "policy_fingerprint")
            ),
        )
        output = execute_value(step_id, dict(inputs), resolved_reads, version, policy)
        artifacts.update({key: output for key in _value(manifest, "outputs")})

    return artifacts


full_reexecution = full_reexecution_oracle


def execute_selective(
    manifests: Sequence[Any],
    plan: Any,
    previous_artifacts: Mapping[str, str],
    *,
    current_inputs: Mapping[str, Any] | None = None,
    tool_versions: Mapping[str, str] | None = None,
    policy_fingerprints: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Apply only planned executions, starting with the verified reusable outputs."""
    current_inputs = current_inputs or {}
    tool_versions = tool_versions or {}
    policy_fingerprints = policy_fingerprints or {}
    by_id = {_value(manifest, "step_id"): manifest for manifest in manifests}
    artifacts = {
        key: digest
        for step_id in plan.reuse
        for key, digest in _value(by_id[step_id], "outputs").items()
        if previous_artifacts.get(key) == digest
    }

    for step_id in plan.execute:
        manifest = by_id[step_id]
        inputs = current_inputs.get(step_id, _value(manifest, "inputs"))
        reads = _value(manifest, "reads")
        resolved_reads = {key: artifacts[key] for key in sorted(reads)}
        tool_name = _value(manifest, "tool_name")
        version = tool_versions.get(tool_name, _value(manifest, "tool_version"))
        original_policy = _value(manifest, "policy_fingerprint")
        policy = policy_fingerprints.get(
            step_id, policy_fingerprints.get(original_policy, original_policy)
        )
        output = execute_value(step_id, dict(inputs), resolved_reads, version, policy)
        artifacts.update({key: output for key in _value(manifest, "outputs")})

    return artifacts
