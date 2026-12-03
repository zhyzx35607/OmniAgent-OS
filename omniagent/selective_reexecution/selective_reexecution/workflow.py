"""Deterministic branching DAGs used to verify selective reexecution."""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass
from typing import Any


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


@dataclass(frozen=True)
class SyntheticWorkflow:
    seed: int
    manifests: tuple[dict[str, Any], ...]
    inputs: dict[str, dict[str, Any]]
    outputs: dict[str, str]
    parents: dict[str, tuple[str, ...]]


def execute_value(
    step_id: str,
    inputs: dict[str, Any],
    reads: dict[str, str],
    tool_version: str,
    policy_fingerprint: str,
) -> str:
    """Return the synthetic tool output from only the step's declared dependencies."""
    return digest(
        {
            "inputs": inputs,
            "reads": dict(sorted(reads.items())),
            "step_id": step_id,
            "tool_version": tool_version,
            "policy_fingerprint": policy_fingerprint,
        }
    )


def generate_workflow(seed: int, steps: int) -> SyntheticWorkflow:
    """Build a reproducible topologically ordered graph with fan-out and fan-in."""
    if steps < 1:
        raise ValueError("steps must be positive")
    rng = random.Random(seed)
    manifests: list[dict[str, Any]] = []
    inputs_by_step: dict[str, dict[str, Any]] = {}
    outputs: dict[str, str] = {}
    parents_by_step: dict[str, tuple[str, ...]] = {}

    for index in range(steps):
        step_id = f"step-{index:05d}"
        parent_count = 0 if index == 0 else rng.choices((1, 2, 3), weights=(5, 3, 1))[0]
        parent_indexes = sorted(rng.sample(range(index), min(index, parent_count)))
        parent_ids = tuple(f"step-{parent:05d}" for parent in parent_indexes)
        reads = {
            f"artifact:{parent_id}": outputs[f"artifact:{parent_id}"]
            for parent_id in parent_ids
        }
        inputs = {"seed": seed, "step": index, "source": (seed * 31 + index * 17) % 997}
        tool_version = "1"
        policy_fingerprint = "policy-v1"
        output_digest = execute_value(
            step_id, inputs, reads, tool_version, policy_fingerprint
        )
        artifact_key = f"artifact:{step_id}"
        manifest = {
            "schema_version": 1,
            "step_id": step_id,
            "input_digest": digest(inputs),
            "inputs": inputs,
            "reads": reads,
            "outputs": {artifact_key: output_digest},
            "tool_name": "synthetic-tool",
            "tool_version": tool_version,
            "policy_fingerprint": policy_fingerprint,
            "determinism": "deterministic",
            "reads_declared": True,
        }
        manifests.append(manifest)
        inputs_by_step[step_id] = inputs
        outputs[artifact_key] = output_digest
        parents_by_step[step_id] = parent_ids

    return SyntheticWorkflow(
        seed,
        tuple(manifests),
        inputs_by_step,
        outputs,
        parents_by_step,
    )


def changed_inputs(
    workflow: SyntheticWorkflow, fraction: float, seed: int
) -> dict[str, dict[str, Any]]:
    if not 0 <= fraction <= 1:
        raise ValueError("change fraction must be between zero and one")
    rng = random.Random(seed)
    count = min(len(workflow.manifests), round(len(workflow.manifests) * fraction))
    selected = set(rng.sample(range(len(workflow.manifests)), count))
    changed: dict[str, dict[str, Any]] = {}
    for index in sorted(selected):
        manifest = workflow.manifests[index]
        inputs = dict(workflow.inputs[manifest["step_id"]])
        inputs["source"] = (inputs["source"] + 1) % 997
        changed[manifest["step_id"]] = inputs
    return changed
