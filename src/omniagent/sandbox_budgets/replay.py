"""Deterministic JSONL replay of sandbox resource measurements."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .core import BudgetLimits, BudgetPolicy, TerminationReason

_LIMITS = {
    "cpu_time_ms": TerminationReason.CPU_LIMIT,
    "memory_bytes": TerminationReason.MEMORY_LIMIT,
    "output_bytes": TerminationReason.OUTPUT_LIMIT,
    "wall_time_ms": TerminationReason.WALL_LIMIT,
}


def replay(workload: dict[str, Any]) -> list[dict[str, object]]:
    if not isinstance(workload, dict) or not isinstance(workload.get("run"), dict):
        raise ValueError("workload requires a run policy")
    run = workload["run"]
    policy = BudgetPolicy(run["run_id"], BudgetLimits(**run["limits"]))
    tools = workload.get("tools", [])
    if not isinstance(tools, list):
        raise ValueError("tools must be an array")
    seen: set[str] = set()
    rows = []
    for raw in sorted(tools, key=lambda item: item["tool_id"]):
        tool_id = raw.get("tool_id")
        if not isinstance(tool_id, str) or not tool_id or tool_id in seen:
            raise ValueError("tool ids must be unique non-empty strings")
        seen.add(tool_id)
        usage = raw.get("usage", {})
        if not isinstance(usage, dict) or set(usage) - set(_LIMITS):
            raise ValueError("usage contains an unknown resource")
        limits = policy.limits.inherited(
            BudgetLimits(**{key: raw.get("limits", {}).get(key, value)
                            for key, value in policy.limits.to_dict().items()})
        )
        actual = {key: usage.get(key, 0) for key in _LIMITS}
        reason = next((reason.value for key, reason in _LIMITS.items()
                       if actual[key] > getattr(limits, key)), None)
        if "output_bytes" in actual:
            actual["output_bytes"] = min(actual["output_bytes"], limits.output_bytes)
        rows.append({"run_id": policy.run_id, "tool_id": tool_id,
                     "termination_reason": reason, "usage": actual,
                     "utilization": {key: (actual[key] / getattr(limits, key)
                                            if getattr(limits, key) else 0.0)
                                     for key in _LIMITS}})
    return rows


def replay_jsonl(path: str | Path) -> str:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    if len(lines) != 1:
        raise ValueError("input JSONL must contain exactly one seeded workload")
    rows = replay(json.loads(lines[0]))
    return "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n"
                   for row in rows)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="omniagent-sandbox-budget-replay")
    parser.add_argument("workload", help="JSONL workload")
    args = parser.parse_args()
    print(replay_jsonl(args.workload), end="")


if __name__ == "__main__":
    main()
