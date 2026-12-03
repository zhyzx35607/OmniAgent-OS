"""Seeded end-to-end checks against an independent full-reexecution oracle."""

from __future__ import annotations

import argparse
import json
import random
from typing import Any

from .oracle import execute_selective, full_reexecution_oracle
from .planner import plan_reexecution
from .workflow import changed_inputs, generate_workflow


def verify(seed: int, graphs: int, compare_full_reexecution: bool) -> dict[str, Any]:
    if graphs < 1:
        raise ValueError("graphs must be positive")
    sizes = random.Random(seed)
    executions = 0
    reuses = 0

    for graph_number in range(graphs):
        workflow = generate_workflow(seed + graph_number, sizes.randint(8, 64))
        baseline = full_reexecution_oracle(workflow.manifests)
        if baseline != workflow.outputs:
            raise AssertionError(f"generated outputs disagree with oracle in graph {graph_number}")
        inputs: dict[str, dict[str, Any]] = {}
        versions: dict[str, str] = {}
        policies: dict[str, str] = {}

        if graph_number % 3 == 0:
            inputs = changed_inputs(workflow, 0.12, seed + graph_number * 13)
        elif graph_number % 3 == 1:
            versions = {"synthetic-tool": "2"}
        else:
            step_index = sizes.randrange(len(workflow.manifests))
            step_id = workflow.manifests[step_index]["step_id"]
            policies = {step_id: "policy-v2"}

        plan = plan_reexecution(
            workflow.manifests,
            current_inputs=inputs,
            tool_versions=versions,
            policy_fingerprints=policies,
            available_artifacts=workflow.outputs,
        )
        all_steps = {manifest["step_id"] for manifest in workflow.manifests}
        planned_steps = set(plan.execute) | set(plan.reuse)
        if planned_steps != all_steps or set(plan.execute) & set(plan.reuse):
            raise AssertionError(f"plan did not partition graph {graph_number}")
        order = {manifest["step_id"]: index for index, manifest in enumerate(workflow.manifests)}
        if list(plan.execute) != sorted(plan.execute, key=order.__getitem__):
            raise AssertionError(f"execution plan is not topological for graph {graph_number}")
        executions += len(plan.execute)
        reuses += len(plan.reuse)

        if compare_full_reexecution:
            selective = execute_selective(
                workflow.manifests,
                plan,
                workflow.outputs,
                current_inputs=inputs,
                tool_versions=versions,
                policy_fingerprints=policies,
            )
            oracle = full_reexecution_oracle(
                workflow.manifests,
                current_inputs=inputs,
                tool_versions=versions,
                policy_fingerprints=policies,
            )
            if selective != oracle:
                mismatches = sorted(key for key in set(selective) | set(oracle)
                                    if selective.get(key) != oracle.get(key))
                raise AssertionError(
                    f"selective outputs diverged from full reexecution in graph "
                    f"{graph_number}: {mismatches[:5]}"
                )

    return {
        "seed": seed,
        "graphs": graphs,
        "compared_with_full_reexecution": compare_full_reexecution,
        "planned_executions": executions,
        "reused_steps": reuses,
        "status": "ok",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=41)
    parser.add_argument("--graphs", type=int, default=200)
    parser.add_argument("--compare-full-reexecution", action="store_true")
    args = parser.parse_args()
    print(json.dumps(verify(args.seed, args.graphs, args.compare_full_reexecution), sort_keys=True))


if __name__ == "__main__":
    main()
