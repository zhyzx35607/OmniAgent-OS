"""Evaluate JSON scenarios against a capability policy."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .engine import Capability, EvaluationContext, Policy, Principal, evaluate

_MAX_SCENARIOS = 10000
_MAX_SCENARIO_BYTES = 16 * 1024 * 1024


def _capabilities(value: Any) -> tuple[Capability, ...]:
    if not isinstance(value, list):
        raise ValueError("capabilities must be an array")
    result = []
    for item in value:
        if isinstance(item, str):
            result.append(Capability(item))
        elif isinstance(item, dict) and not set(item) - {"name", "resource", "operations"}:
            operations = item.get("operations", ["*"])
            if not isinstance(operations, list):
                raise ValueError("capability operations must be an array")
            result.append(
                Capability(item.get("name"), item.get("resource", "*"), tuple(operations))
            )
        else:
            raise ValueError("invalid capability")
    return tuple(result)


def _scenario(row: Any, policy: Policy, bound: int) -> dict[str, Any]:
    fields = {"principal", "context", "now"}
    if not isinstance(row, dict) or set(row) - fields:
        raise ValueError("scenario must contain principal, context, and optional now")
    principal_raw, context_raw = row.get("principal"), row.get("context")
    if not isinstance(principal_raw, dict) or set(principal_raw) - {
        "id",
        "capabilities",
        "attributes",
    }:
        raise ValueError("principal has invalid fields")
    if not isinstance(context_raw, dict) or set(context_raw) - {
        "action",
        "resource",
        "run_id",
        "attributes",
        "requested_capabilities",
        "resources",
    }:
        raise ValueError("context has invalid fields")
    if "id" not in principal_raw or "action" not in context_raw:
        raise ValueError("principal.id and context.action are required")
    principal = Principal(
        principal_raw["id"],
        _capabilities(principal_raw.get("capabilities", [])),
        principal_raw.get("attributes", {}),
    )
    context = EvaluationContext(
        context_raw["action"],
        context_raw.get("resource", "*"),
        context_raw.get("run_id", ""),
        context_raw.get("attributes", {}),
        _capabilities(context_raw.get("requested_capabilities", [])),
        context_raw.get("resources", {}),
        row.get("now", 0),
    )
    return evaluate(policy, principal=principal, context=context, max_evaluations=bound).to_dict()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent-capability-policy")
    parser.add_argument("--policy", required=True)
    parser.add_argument("--scenarios", required=True, help="JSON array, object, or JSONL")
    parser.add_argument("--max-evaluations", type=int, default=1000)
    args = parser.parse_args(argv)
    try:
        if args.max_evaluations < 0:
            raise ValueError("max-evaluations must be nonnegative")
        policy = Policy.load(args.policy)
        with Path(args.scenarios).open("rb") as source:
            scenario_bytes = source.read(_MAX_SCENARIO_BYTES + 1)
        if len(scenario_bytes) > _MAX_SCENARIO_BYTES:
            raise ValueError(f"scenario file exceeds {_MAX_SCENARIO_BYTES} bytes")
        content = scenario_bytes.decode("utf-8")
        try:
            scenarios = json.loads(content)
        except json.JSONDecodeError:
            scenarios = [json.loads(line) for line in content.splitlines() if line.strip()]
        if isinstance(scenarios, dict):
            scenarios = [scenarios]
        if not isinstance(scenarios, list):
            raise ValueError("scenarios must be an array or object")
        if len(scenarios) > _MAX_SCENARIOS:
            raise ValueError(f"scenarios must contain at most {_MAX_SCENARIOS} entries")
        decisions = [_scenario(row, policy, args.max_evaluations) for row in scenarios]
        for decision in decisions:
            print(
                json.dumps(
                    decision,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
            )
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        print(f"capability policy evaluation failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
