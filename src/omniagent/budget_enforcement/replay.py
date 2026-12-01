"""Stable JSONL workload replay for budget admission and preemption."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..runtime_budget import BudgetLimits
from .engine import BudgetEngine


def replay(value: dict[str, Any]) -> list[dict[str, object]]:
    if not isinstance(value, dict) or not isinstance(value.get("run_id"), str):
        raise ValueError("workload requires a string run_id")
    engine = BudgetEngine(value["run_id"], BudgetLimits(**value["limits"]),
                          deadline_ms=value.get("deadline_ms"))
    owners = {engine.run.owner: engine.run}
    for raw in sorted(value.get("owners", []), key=lambda item: item["id"]):
        parent = owners.get(raw.get("parent", engine.run.owner))
        if parent is None:
            raise ValueError(f"unknown owner parent {raw.get('parent')!r}")
        owners[raw["id"]] = parent.child(raw["id"], BudgetLimits(**raw["limits"]))

    rows: list[dict[str, object]] = []
    requests = value.get("requests", [])
    if not isinstance(requests, list):
        raise ValueError("requests must be an array")
    ordered = sorted(requests, key=lambda request: (request.get("ordinal", 0),
                                                     request.get("id", "")))
    seen: set[str] = set()
    for request in ordered:
        request_id = request.get("id")
        if not isinstance(request_id, str) or not request_id or request_id in seen:
            raise ValueError("request ids must be unique non-empty strings")
        seen.add(request_id)
        owner_id = request.get("owner", engine.run.owner)
        owner = owners.get(owner_id)
        if owner is None:
            raise ValueError(f"unknown owner {owner_id!r}")
        if not engine.checkpoint(now_ms=request.get("now_ms", engine.now_ms)):
            rows.append({"kind": "preempted", "request_id": request_id,
                         "reason": engine.run.cancellation.reason})
            continue
        decision = engine.admit(owner, request_id, request.get("reserve", {}),
                                now_ms=engine.now_ms)
        rows.append({"kind": "admission", "request_id": request_id,
                     "decision": decision.to_dict()})
        if not decision.admitted:
            continue
        result = request.get("result")
        if "result" in request:
            engine.commit_result(request_id, result)
        if "actual" in request:
            owner.settle(request_id, request["actual"])
        if request.get("preempt_after_commit"):
            engine.run.cancellation.cancel("requested")
            rows.append({"kind": "preempted", "request_id": request_id,
                         "reason": "requested",
                         "committed": request_id in engine.committed_results})
        elif "actual" not in request:
            owner.release(request_id)

    rows.append({"kind": "summary", "run_id": engine.run.owner,
                 "budget": engine.run.report(),
                 "active_reservations": sorted(engine.run._reservations),
                 "committed_results": engine.committed_results})
    return rows


def replay_jsonl(path: str | Path) -> str:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    if len(lines) != 1:
        raise ValueError("input JSONL must contain exactly one workload record")
    rows = replay(json.loads(lines[0]))
    return "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n"
                   for row in rows)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="omniagent-budget-replay")
    parser.add_argument("workload", help="JSONL file containing one workload")
    args = parser.parse_args()
    print(replay_jsonl(args.workload), end="")


if __name__ == "__main__":
    main()
