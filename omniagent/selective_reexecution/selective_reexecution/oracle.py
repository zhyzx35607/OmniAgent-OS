"""Independent full-reexecution reference for synthetic verification graphs."""

from __future__ import annotations

from typing import Any

from .synthetic import digest_json, input_artifact_id, output_artifact_id


def full_reexecution_oracle(
    workflow: Any, *, input_overrides: dict[str, Any] | None = None
) -> dict[str, dict[str, str]]:
    """Recompute every artifact from scratch, without consulting a plan or cache.

    This deliberately evaluates the complete graph for each call. The only shared
    code with the selective runner is canonical hashing and stable artifact naming;
    it does not invoke or depend on planner logic.
    """
    overrides = input_overrides or {}
    known = {step.step_id for step in workflow.steps}
    if len(known) != len(workflow.steps):
        raise ValueError("synthetic workflow contains duplicate step ids")

    outputs: dict[str, dict[str, str]] = {}
    for step in workflow.steps:
        missing = [dependency for dependency in step.dependencies if dependency not in known]
        if missing:
            raise ValueError(f"{step.step_id} has unknown dependencies: {missing}")
        unavailable = [dependency for dependency in step.dependencies if dependency not in outputs]
        if unavailable:
            raise ValueError(
                f"workflow is not topologically ordered at {step.step_id}: {unavailable}"
            )

        value = overrides.get(step.step_id, step.input_value)
        reads = {input_artifact_id(step.step_id): digest_json({"value": value})}
        for dependency in step.dependencies:
            parent_artifact = output_artifact_id(dependency)
            reads[parent_artifact] = outputs[dependency][parent_artifact]
        payload = {
            "schema_version": 1,
            "step_id": step.step_id,
            "input_digest": digest_json({"value": value}),
            "read_set": dict(sorted(reads.items())),
            "tool_identity": step.tool_identity,
            "policy_fingerprint": step.policy_fingerprint,
            "determinism": step.determinism,
            "replay_contract": step.replay_contract,
        }
        outputs[step.step_id] = {
            output_artifact_id(step.step_id): digest_json(payload)
        }
    return outputs
