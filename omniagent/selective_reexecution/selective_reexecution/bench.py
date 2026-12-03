"""Measure selective planning and verify outputs against full recomputation."""

from __future__ import annotations

import argparse
import json
import time
from typing import Any

from .oracle import execute_selective, full_reexecution_oracle
from .planner import plan_reexecution
from .workflow import changed_inputs, generate_workflow


def run(steps: int, change_fraction: float, assert_identical_outputs: bool) -> dict[str, Any]:
    workflow = generate_workflow(41, steps)
    inputs = changed_inputs(workflow, change_fraction, 42)

    started = time.perf_counter()
    plan = plan_reexecution(
        workflow.manifests,
        current_inputs=inputs,
        available_artifacts=workflow.outputs,
    )
    plan_seconds = time.perf_counter() - started

    started = time.perf_counter()
    selective = execute_selective(
        workflow.manifests, plan, workflow.outputs, current_inputs=inputs
    )
    selective_seconds = time.perf_counter() - started

    started = time.perf_counter()
    oracle = full_reexecution_oracle(workflow.manifests, current_inputs=inputs)
    full_seconds = time.perf_counter() - started
    identical = selective == oracle
    if assert_identical_outputs and not identical:
        raise AssertionError("selective outputs differ from full reexecution")

    return {
        "steps": steps,
        "change_fraction": change_fraction,
        "changed_input_steps": len(inputs),
        "planned_steps": len(plan.execute),
        "reused_steps": len(plan.reuse),
        "outputs_identical": identical,
        "plan_seconds": round(plan_seconds, 6),
        "selective_execution_seconds": round(selective_seconds, 6),
        "full_reexecution_seconds": round(full_seconds, 6),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--steps", type=int, default=10_000)
    parser.add_argument("--change-fraction", type=float, default=0.01)
    parser.add_argument("--assert-identical-outputs", action="store_true")
    parser.add_argument("--report-json", action="store_true")
    args = parser.parse_args()
    report = run(args.steps, args.change_fraction, args.assert_identical_outputs)
    if args.report_json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(
            f"steps={report['steps']} planned={report['planned_steps']} "
            f"reused={report['reused_steps']} identical={report['outputs_identical']} "
            f"plan_seconds={report['plan_seconds']:.6f}"
        )


if __name__ == "__main__":
    main()
