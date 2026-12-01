import json

import pytest

from omniagent.scheduler import ResourceBudget, TaskSpec, simulate


def test_dependency_order_capacity_and_replay_are_deterministic():
    tasks = [
        TaskSpec("root", 5, 3),
        TaskSpec("left", 7, 4, ("root",), priority=2),
        TaskSpec("right", 4, 2, ("root",), priority=1),
        TaskSpec("last", 2, 1, ("left", "right")),
    ]
    budget = ResourceBudget(10, 30, 2)
    first = simulate(tasks, budget, seed=19)
    second = simulate(tasks, budget, seed=19)
    assert first.canonical_json().encode() == second.canonical_json().encode()
    admissions = {event["task_id"]: event["time_ms"] for event in first.events
                  if event["type"] == "admission"}
    assert admissions["left"] >= 5 and admissions["right"] >= 5
    assert first.metrics["peak_workers"] <= budget.max_workers
    assert first.metrics["tokens_committed"] <= budget.max_tokens
    assert json.loads(first.canonical_json())["metrics"] == first.metrics


def test_deadline_budget_and_explicit_cancellation_emit_decisions():
    tasks = [TaskSpec("late", 8, 1, deadline_ms=4),
             TaskSpec("expensive", 2, 9), TaskSpec("cancel", 2, 1)]
    result = simulate(tasks, ResourceBudget(5, 20, 1), cancelled=("cancel",))
    decisions = {(event["task_id"], event["type"], event.get("reason"))
                 for event in result.events}
    assert ("late", "deferral", "task_deadline") in decisions
    assert ("expensive", "budget_exhaustion", "token_budget") in decisions
    assert ("cancel", "cancellation", "requested") in decisions


def test_rejects_dependency_cycles_and_invalid_budget():
    with pytest.raises(ValueError, match="cycle"):
        simulate([TaskSpec("a", 1, 0, ("b",)), TaskSpec("b", 1, 0, ("a",))],
                 ResourceBudget(1, 1, 1))
    with pytest.raises(ValueError, match="positive"):
        ResourceBudget(1, 1, 0)
