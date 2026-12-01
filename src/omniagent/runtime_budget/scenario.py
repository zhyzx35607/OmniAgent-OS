"""Seeded, deterministic budget scenario runner used by the CLI and tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .model import BudgetEvent, BudgetExceeded, BudgetLimits, BudgetTree, CancellationToken


def _limits(value: object, where: str) -> BudgetLimits:
    if not isinstance(value, dict):
        raise ValueError(f"{where} limits must be an object")
    required = {"wall_time_ms", "model_tokens", "tool_calls", "child_agents"}
    if set(value) != required:
        raise ValueError(f"{where} limits require exactly {sorted(required)}")
    try:
        return BudgetLimits(**value)
    except TypeError as error:
        raise ValueError(f"invalid {where} limits: {error}") from error


def run_scenario(value: dict[str, Any]) -> dict[str, object]:
    """Apply deterministic reservations in declared order; never uses clock or randomness."""
    if not isinstance(value, dict) or not isinstance(value.get("run_id"), str):
        raise ValueError("scenario requires a string run_id")
    run = BudgetTree(value["run_id"], _limits(value.get("limits"), "run"))
    run.events.append(BudgetEvent("run.started", run.owner))
    outcomes: list[dict[str, object]] = []
    agents = value.get("agents", [])
    if not isinstance(agents, list):
        raise ValueError("agents must be an array")
    by_id: dict[str, BudgetTree] = {run.owner: run}
    for agent in agents:
        if not isinstance(agent, dict) or not isinstance(agent.get("id"), str):
            raise ValueError("each agent requires a string id")
        parent_id = agent.get("parent", run.owner)
        parent = by_id.get(parent_id)
        if parent is None:
            raise ValueError(f"unknown parent {parent_id!r}")
        try:
            if run.cancellation.cancelled:
                outcomes.append({"agent": agent["id"], "status": "cancelled",
                                 "reason": run.cancellation.reason})
                continue
            budget = parent.child(agent["id"], _limits(agent.get("limits"), agent["id"]))
        except BudgetExceeded as error:
            outcomes.append({"agent": agent["id"], "status": "budget_exhausted",
                             "exhaustion": error.to_dict()})
            continue
        by_id[agent["id"]] = budget
        usage = agent.get("usage", {})
        if not isinstance(usage, dict):
            raise ValueError("agent usage must be an object")
        try:
            for resource, amount in usage.items():
                budget.reserve(resource, amount)
            outcomes.append({"agent": agent["id"], "status": "completed"})
            run.events.append(BudgetEvent("agent.completed", agent["id"]))
        except BudgetExceeded as error:
            outcomes.append({"agent": agent["id"], "status": "budget_exhausted",
                             "exhaustion": error.to_dict()})
    return {"run_id": run.owner,
            "status": "cancelled" if run.cancellation.cancelled else "completed",
            "budget": run.report(), "outcomes": outcomes,
            "events": [event.to_dict() for event in run.events]}


def run_scenario_file(path: str | Path) -> str:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    return json.dumps(run_scenario(value), sort_keys=True, separators=(",", ":")) + "\n"


def cancellation_token(parent: CancellationToken | None = None) -> CancellationToken:
    """Named helper for callers that need a standalone parent-linked token."""
    return CancellationToken(parent)
