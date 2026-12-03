"""High-signal functional verification against the independent full-run oracle."""

from __future__ import annotations

import argparse
import json
import sys

from .planner import plan_reexecution
from .synthetic import generate_workflow


def verify(*, seed: int = 41, graphs: int = 200, compare_full_reexecution: bool = False) -> dict:
    if graphs < 1:
        raise ValueError("graphs must be positive")
    checked = 0
    total_reexecuted = 0
    for offset in range(graphs):
        workflow = generate_workflow(seed + offset, steps=8 + (offset % 25))
        changed, changes = workflow.with_changes(seed=seed * 1009 + offset, change_fraction=0.2)
        plan = plan_reexecution(
            workflow.manifests,
            external_artifacts=workflow.external_artifacts,
            **changes,
        )
        if not plan.valid:
            raise AssertionError(f"generated graph {offset} is not plannable: {plan.diagnostics}")
        if compare_full_reexecution:
            baseline_outputs = workflow.run_full()
            full_outputs = changed.run_full()
            selective_outputs = changed.run_selective(plan, baseline_outputs)
            if selective_outputs != full_outputs:
                differing = sorted(
                    step_id for step_id in full_outputs
                    if selective_outputs.get(step_id) != full_outputs[step_id]
                )
                raise AssertionError(
                    f"selective outputs differ from full reexecution at {differing[:8]}"
                )
            expected_steps = set(full_outputs)
            if set(selective_outputs) != expected_steps:
                raise AssertionError("selective result omitted workflow outputs")
        checked += 1
        total_reexecuted += len(plan.reexecute_steps)
    return {
        "seed": seed,
        "graphs": checked,
        "compare_full_reexecution": compare_full_reexecution,
        "mean_reexecuted_steps": round(total_reexecuted / checked, 3),
        "status": "ok",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=41)
    parser.add_argument("--graphs", type=int, default=200)
    parser.add_argument("--compare-full-reexecution", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = verify(seed=args.seed, graphs=args.graphs,
                        compare_full_reexecution=args.compare_full_reexecution)
    except (ValueError, AssertionError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}, sort_keys=True),
              file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
