from concurrent.futures import ThreadPoolExecutor

import pytest

from omniagent.run_budget import Budget, BudgetAllocator, BudgetExhausted, Scope
from omniagent.run_budget.allocation import ChildTask, allocate
from omniagent.run_budget.scenario import run_scenario


def allocator():
    return BudgetAllocator(
        [
            Scope(
                "run", None, Budget(tokens=100, tool_calls=10, wall_time_ms=500, delegated_agents=2)
            ),
            Scope(
                "alpha",
                "run",
                Budget(tokens=60, tool_calls=8, wall_time_ms=300, delegated_agents=1),
            ),
            Scope(
                "beta", "run", Budget(tokens=60, tool_calls=8, wall_time_ms=300, delegated_agents=1)
            ),
            Scope(
                "nested",
                "alpha",
                Budget(tokens=20, tool_calls=3, wall_time_ms=100, delegated_agents=0),
            ),
        ]
    )


def test_concurrent_reservations_are_atomic_and_replayable():
    ledger = allocator()

    def reserve(index):
        try:
            ledger.reserve(f"job-{index}", "alpha", {"tokens": 30})
            return "allocated"
        except BudgetExhausted:
            return "denied"

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(reserve, range(8)))
    assert outcomes.count("allocated") == 2
    assert ledger.summary()["scopes"]["run"]["reserved"]["tokens"] == 60
    replayed = BudgetAllocator.replay(list(ledger.scopes.values()), ledger.events)
    assert replayed.summary() == ledger.summary()
    assert sum(event.kind == "denied" for event in ledger.events) == 6


def test_nested_limit_release_and_parent_exhaustion():
    ledger = allocator()
    ledger.reserve("nested-work", "nested", {"tokens": 20})
    with pytest.raises(BudgetExhausted) as failure:
        ledger.reserve("too-large", "nested", {"tokens": 1})
    assert failure.value.scope_id == "nested"
    ledger.release("nested-work")
    ledger.reserve("parent-cap", "alpha", {"tokens": 60})
    with pytest.raises(BudgetExhausted) as parent_failure:
        ledger.reserve("sibling", "beta", {"tokens": 50})
    assert parent_failure.value.scope_id == "run"
    assert ledger.summary()["scopes"]["beta"]["reserved"]["tokens"] == 0


def test_commit_cannot_overrun_tighter_parent_limit():
    ledger = allocator()
    ledger.reserve("held", "alpha", {"tokens": 40})
    ledger.reserve("parent-use", "beta", {"tokens": 60})
    with pytest.raises(BudgetExhausted) as failure:
        ledger.commit("held", {"tokens": 41})
    assert failure.value.scope_id == "run"
    assert ledger.summary()["active_reservations"]["held"]["amounts"]["tokens"] == 40


def test_allocation_order_and_scenario_jsonl_shape():
    ledger = allocator()
    outcomes = allocate(
        ledger,
        "run",
        [
            ChildTask("low", "beta", Budget(tokens=60), priority=0),
            ChildTask("high", "alpha", Budget(tokens=60), priority=5),
        ],
    )
    assert [item["status"] for item in outcomes] == ["allocated", "denied"]
    scenario = run_scenario(
        {
            "scopes": [{"scope_id": "run", "limits": {"tokens": 10}}],
            "operations": [
                {"op": "reserve", "id": "one", "scope": "run", "amounts": {"tokens": 11}}
            ],
        }
    )
    assert scenario["outcomes"][0]["status"] == "denied"
    assert scenario["summary"]["events"][0]["kind"] == "denied"
