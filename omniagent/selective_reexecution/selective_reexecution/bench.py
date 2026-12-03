"""Reproducible planner and selective-output benchmark."""

from __future__ import annotations

import argparse
import json
import sys
from time import perf_counter

from .planner import plan_reexecution
from .synthetic import generate_workflow


def benchmark(*, steps: int = 10_000, change_fraction: float = 0.01,
              assert_identical_outputs: bool = False) -> dict:
    if steps < 1:
        raise ValueError("steps must be positive")
    if not 0 <= change_fraction <= 1:
        raise ValueError("change-fraction must be between 0 and 1")
    start = perf_counter()
    workflow = generate_workflow(seed=41, steps=steps)
    changed, changes = workflow.with_changes(seed=1041, change_fraction=change_fraction)
    baseline_outputs = workflow.run_full()
    plan = plan_reexecution(
        workflow.manifests,
        external_artifacts=workflow.external_artifacts,
        **changes,
    )
    if not plan.valid:
        raise AssertionError(f"generated graph is not plannable: {plan.diagnostics}")
    selective_outputs = changed.run_selective(plan, baseline_outputs)
    identical = None
    if assert_identical_outputs:
        full_outputs = changed.run_full()
        identical = selective_outputs == full_outputs
        if not identical:
            differing = sorted(
                step_id for step_id in full_outputs
                if selective_outputs.get(step_id) != full_outputs[step_id]
            )
            raise AssertionError(f"selective outputs differ from full run at {differing[:8]}")
    elapsed = perf_counter() - start
    return {
        "steps": steps,
        "change_fraction": change_fraction,
        "reexecuted_steps": len(plan.reexecute_steps),
        "reused_steps": len(plan.reusable_steps),
        "outputs_identical_to_full_run": identical,
        "elapsed_seconds": round(elapsed, 6),
        "status": "ok",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--steps", type=int, default=10_000)
    parser.add_argument("--change-fraction", type=float, default=0.01)
    parser.add_argument("--assert-identical-outputs", action="store_true")
    parser.add_argument("--report-json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = benchmark(steps=args.steps, change_fraction=args.change_fraction,
                           assert_identical_outputs=args.assert_identical_outputs)
    except (ValueError, AssertionError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}, sort_keys=True),
              file=sys.stderr)
        return 1
    if args.report_json:
        print(json.dumps(result, sort_keys=True))
    else:
        print("Selective reexecution benchmark")
        print(f"{result['reexecuted_steps']} of {result['steps']} steps require execution")
        print(f"{result['elapsed_seconds']:.6f}s; status {result['status']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
