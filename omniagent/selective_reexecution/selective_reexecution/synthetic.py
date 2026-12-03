"""Deterministic branching workflows for selective-reexecution verification."""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, replace
from typing import Any


def digest_json(value: Any) -> str:
    """SHA-256 over stable compact JSON, used for synthetic inputs and artifacts."""
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def input_artifact_id(step_id: str) -> str:
    return f"input:{step_id}"


def output_artifact_id(step_id: str) -> str:
    return f"step:{step_id}:output"


@dataclass(frozen=True, slots=True)
class SyntheticStep:
    """A pure transformation whose declared reads are its input and parent outputs."""

    step_id: str
    dependencies: tuple[str, ...]
    input_value: int
    tool_name: str = "synthetic.transform"
    tool_version: str = "1.0"
    policy: str = "policy-v1"
    determinism: str = "deterministic"
    replay_contract: str | None = None

    @property
    def tool_identity(self) -> str:
        return f"{self.tool_name}@{self.tool_version}"

    @property
    def policy_fingerprint(self) -> str:
        return digest_json({"policy": self.policy})


@dataclass(frozen=True, slots=True)
class SyntheticWorkflow:
    """A small, reproducible DAG with manifest and full-run views."""

    steps: tuple[SyntheticStep, ...]

    @property
    def external_artifacts(self) -> dict[str, str]:
        return {
            input_artifact_id(step.step_id): digest_json({"value": step.input_value})
            for step in self.steps
        }

    @property
    def manifests(self) -> tuple[dict[str, Any], ...]:
        outputs = self.run_full()
        external = self.external_artifacts
        manifests: list[dict[str, Any]] = []
        for step in self.steps:
            reads = {input_artifact_id(step.step_id): external[input_artifact_id(step.step_id)]}
            for dependency in step.dependencies:
                reads[output_artifact_id(dependency)] = outputs[dependency][
                    output_artifact_id(dependency)
                ]
            manifests.append(
                {
                    "schema_version": 1,
                    "step_id": step.step_id,
                    "input_digest": digest_json({"value": step.input_value}),
                    "read_set": dict(sorted(reads.items())),
                    "output_artifacts": outputs[step.step_id],
                    "tool_identity": step.tool_identity,
                    "policy_fingerprint": step.policy_fingerprint,
                    "determinism": step.determinism,
                    "replay_contract": step.replay_contract,
                }
            )
        return tuple(manifests)

    def run_full(
        self, input_overrides: dict[str, Any] | None = None
    ) -> dict[str, dict[str, str]]:
        """Independently execute every node from scratch and return its artifacts.

        ``input_overrides`` maps step ids to replacement input values. Tool and policy
        edits are represented by constructing a changed workflow via ``with_changes``.
        """
        from .oracle import full_reexecution_oracle

        return full_reexecution_oracle(self, input_overrides=input_overrides)

    def run_selective(
        self,
        plan: Any,
        previous_outputs: dict[str, dict[str, str]],
        *,
        input_overrides: dict[str, Any] | None = None,
        tool_identity_overrides: dict[str, str] | None = None,
        policy_fingerprint_overrides: dict[str, str] | None = None,
    ) -> dict[str, dict[str, str]]:
        """Reuse prior outputs except for nodes explicitly scheduled by a plan."""
        return selective_reexecution(
            self,
            plan,
            previous_outputs,
            input_overrides=input_overrides,
            tool_identity_overrides=tool_identity_overrides,
            policy_fingerprint_overrides=policy_fingerprint_overrides,
        )

    def with_changes(
        self, *, seed: int, change_fraction: float
    ) -> tuple[SyntheticWorkflow, dict[str, dict[str, Any]]]:
        """Mutate direct step inputs, tool versions, or policies deterministically.

        The result contains the changed workflow plus maps ready to pass into the
        planner. A change to a step tool or policy updates that step's manifest fields;
        the planner is responsible for dependency-closure invalidation.
        """
        if not 0.0 <= change_fraction <= 1.0:
            raise ValueError("change_fraction must be between 0 and 1")
        if not self.steps or change_fraction == 0:
            return self, {
                "input_digests": {},
                "tool_identities": {},
                "policy_fingerprints": {},
            }

        count = max(1, round(len(self.steps) * change_fraction))
        rng = random.Random(seed)
        selected = sorted(rng.sample(range(len(self.steps)), min(count, len(self.steps))))
        updated = list(self.steps)
        input_digests: dict[str, str] = {}
        tool_identities: dict[str, str] = {}
        policy_fingerprints: dict[str, str] = {}
        for slot, index in enumerate(selected):
            step = updated[index]
            if slot % 3 == 0:
                step = replace(step, input_value=step.input_value + 1)
                input_digests[step.step_id] = digest_json({"value": step.input_value})
            elif slot % 3 == 1:
                step = replace(step, tool_version=f"{step.tool_version}+1")
                tool_identities[step.step_id] = step.tool_identity
            else:
                step = replace(step, policy=f"{step.policy}+1")
                policy_fingerprints[step.step_id] = step.policy_fingerprint
            updated[index] = step
        changes = {
            "input_digests": input_digests,
            "tool_identities": tool_identities,
            "policy_fingerprints": policy_fingerprints,
        }
        return SyntheticWorkflow(tuple(updated)), changes


def generate_branching_workflow(
    seed: int, step_count: int, *, max_fan_in: int = 3
) -> SyntheticWorkflow:
    """Generate a reproducible DAG with branches and reconverging joins."""
    if step_count < 0:
        raise ValueError("step_count must be non-negative")
    if max_fan_in < 1:
        raise ValueError("max_fan_in must be at least 1")
    rng = random.Random(seed)
    steps: list[SyntheticStep] = []
    for index in range(step_count):
        # Initial roots ensure that the graph has source work; later nodes create
        # random branches and joins while retaining a deterministic topological order.
        dependency_count = 0 if index < 2 else rng.randint(1, min(max_fan_in, index))
        dependencies = tuple(
            f"step-{parent:05d}"
            for parent in sorted(rng.sample(range(index), dependency_count))
        )
        steps.append(
            SyntheticStep(
                step_id=f"step-{index:05d}",
                dependencies=dependencies,
                input_value=rng.randrange(1_000_000),
            )
        )
    return SyntheticWorkflow(tuple(steps))


def generate_workflow(seed: int, steps: int) -> SyntheticWorkflow:
    """CLI-friendly alias for ``generate_branching_workflow``."""
    return generate_branching_workflow(seed, steps)


def selective_reexecution(
    workflow: SyntheticWorkflow,
    plan: Any,
    previous_outputs: dict[str, dict[str, str]],
    *,
    input_overrides: dict[str, Any] | None = None,
    tool_identity_overrides: dict[str, str] | None = None,
    policy_fingerprint_overrides: dict[str, str] | None = None,
) -> dict[str, dict[str, str]]:
    """Apply a plan, executing its selected nodes and retaining verified cache hits.

    This runner has no side effects and is limited to the synthetic deterministic
    graph. ``plan`` may be a planner ``Plan`` or its JSON dictionary representation.
    """
    if isinstance(plan, dict):
        if not plan.get("valid", True):
            raise ValueError("cannot execute an invalid plan")
        selected = set(plan.get("reexecute_steps", ()))
        order = tuple(plan.get("topological_order", ()))
    else:
        if not plan.valid:
            raise ValueError("cannot execute an invalid plan")
        selected = set(plan.reexecute_steps)
        order = tuple(plan.topological_order)
    overrides = input_overrides or {}
    tools = tool_identity_overrides or {}
    policies = policy_fingerprint_overrides or {}

    known = {step.step_id for step in workflow.steps}
    if selected - known:
        raise ValueError(f"plan contains unknown steps: {sorted(selected - known)}")
    if not order:
        order = tuple(step.step_id for step in workflow.steps)
    if len(order) != len(known) or set(order) != known:
        raise ValueError("plan order does not list every workflow step exactly once")
    steps = {step.step_id: step for step in workflow.steps}
    outputs = {
        step_id: dict(artifacts)
        for step_id, artifacts in previous_outputs.items()
        if step_id in known
    }
    completed: set[str] = set()
    for step_id in order:
        step = steps[step_id]
        unavailable = [
            dependency for dependency in step.dependencies if dependency not in completed
        ]
        if unavailable:
            raise ValueError(
                f"plan order places {step_id} before dependencies {unavailable}"
            )
        if step.step_id not in selected:
            if step.step_id not in outputs:
                raise ValueError(f"no verified cached output for reusable step {step.step_id}")
            completed.add(step_id)
            continue
        value = overrides.get(step.step_id, step.input_value)
        reads = {input_artifact_id(step.step_id): digest_json({"value": value})}
        for dependency in step.dependencies:
            reads[output_artifact_id(dependency)] = outputs[dependency][
                output_artifact_id(dependency)
            ]
        manifest_payload = {
            "schema_version": 1,
            "step_id": step.step_id,
            "input_digest": digest_json({"value": value}),
            "read_set": dict(sorted(reads.items())),
            "tool_identity": tools.get(step.step_id, step.tool_identity),
            "policy_fingerprint": policies.get(step.step_id, step.policy_fingerprint),
            "determinism": step.determinism,
            "replay_contract": step.replay_contract,
        }
        outputs[step.step_id] = {
            output_artifact_id(step.step_id): digest_json(manifest_payload)
        }
        completed.add(step_id)
    return outputs
