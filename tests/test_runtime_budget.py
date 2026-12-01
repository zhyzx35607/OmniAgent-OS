from concurrent.futures import ThreadPoolExecutor

import pytest

from omniagent.runtime_budget import BudgetExceeded, BudgetLimits, BudgetTree, run_scenario


def limits(**overrides):
    values = dict(wall_time_ms=100, model_tokens=100, tool_calls=100, child_agents=100)
    values.update(overrides)
    return BudgetLimits(**values)


def test_concurrent_reservations_never_overdraw_shared_run():
    root = BudgetTree("run", limits(model_tokens=50))
    children = [root.child(f"agent-{index}", limits(model_tokens=50)) for index in range(8)]

    def reserve(child):
        try:
            child.reserve("model_tokens", 1)
            return True
        except (BudgetExceeded, RuntimeError):
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        accepted = list(pool.map(reserve, children * 20))
    assert sum(accepted) == 50
    assert root.snapshot().consumed["model_tokens"] == 50
    assert root.snapshot().remaining["model_tokens"] == 0


def test_nested_exhaustion_is_attributed_and_cancels_descendants():
    root = BudgetTree("run", limits(model_tokens=20))
    parent = root.child("parent", limits(model_tokens=5))
    nested = parent.child("nested", limits(model_tokens=20))
    with pytest.raises(BudgetExceeded) as raised:
        nested.reserve("model_tokens", 6)
    assert raised.value.owner == "parent"
    assert raised.value.resource == "model_tokens"
    assert root.cancellation.cancelled
    assert nested.cancellation.cancelled
    assert any(event.kind == "run.budget_exhausted" for event in root.events)


def test_invalid_child_owner_does_not_consume_fanout_budget():
    root = BudgetTree("run", limits(child_agents=1))
    with pytest.raises(ValueError, match="owner must be non-empty"):
        root.child("", limits())
    assert root.snapshot().consumed["child_agents"] == 0


def test_scenario_bounds_fanout_and_reports_exhaustion_deterministically():
    scenario = {
        "run_id": "seed-1",
        "limits": limits(child_agents=1).to_dict(),
        "agents": [
            {"id": "first", "limits": limits().to_dict(), "usage": {"tool_calls": 1}},
            {"id": "second", "limits": limits().to_dict(), "usage": {}},
        ],
    }
    result = run_scenario(scenario)
    assert result["status"] == "cancelled"
    assert result["budget"]["consumed"]["child_agents"] == 1
    assert result["outcomes"][1]["status"] == "budget_exhausted"
    assert result["outcomes"][1]["exhaustion"]["limit"] == "child_agents"
    assert run_scenario(scenario) == result
