"""Execute the package's pure synthetic workflow operations in topological order."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .manifest import StepManifest, digest_json
from .planner import ReexecutionPlan, plan_reexecution


def execute_synthetic(
    manifests: Iterable[StepManifest | Mapping[str, Any]],
    *,
    current_inputs: Mapping[str, Any] | None = None,
    tool_versions: Mapping[str, str] | None = None,
    policy_fingerprints: Mapping[str, str] | None = None,
    available_artifacts: Mapping[str, str] | None = None,
    safe_replay_contracts: Iterable[str] = (),
) -> tuple[ReexecutionPlan, dict[str, str]]:
    """Recompute selected pure synthetic steps and return the resulting artifact map."""
    steps = [item if isinstance(item, StepManifest) else StepManifest.from_dict(item)
             for item in manifests]
    plan = plan_reexecution(
        steps,
        current_inputs=current_inputs,
        tool_versions=tool_versions,
        policy_fingerprints=policy_fingerprints,
        available_artifacts=available_artifacts,
        safe_replay_contracts=safe_replay_contracts,
    )
    artifact_values = dict(available_artifacts or {
        key: digest for step in steps for key, digest in step.outputs.items()
    })
    if plan.blocked:
        raise ValueError(f"execution contains blocked steps: {', '.join(plan.blocked)}")
    by_id = {step.step_id: step for step in steps}
    for step_id in plan.execute:
        step = by_id[step_id]
        read_values = {}
        for artifact in step.reads:
            if artifact not in artifact_values:
                raise ValueError(f"step {step_id!r} is missing read artifact {artifact!r}")
            read_values[artifact] = artifact_values[artifact]
        inputs = (current_inputs or {}).get(step_id, step.inputs)
        tool_version = (tool_versions or {}).get(step.tool_name, step.tool_version)
        policy = (policy_fingerprints or {}).get(
            step_id,
            (policy_fingerprints or {}).get(step.policy_fingerprint, step.policy_fingerprint),
        )
        digest = digest_json({
            "inputs": inputs,
            "reads": dict(sorted(read_values.items())),
            "step_id": step_id,
            "tool_version": tool_version,
            "policy_fingerprint": policy,
        })
        for artifact in step.outputs:
            artifact_values[artifact] = digest
    return plan, artifact_values
