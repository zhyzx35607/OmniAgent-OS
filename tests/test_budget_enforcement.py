from concurrent.futures import ThreadPoolExecutor

from omniagent.budget_enforcement import BudgetEngine
from omniagent.budget_enforcement.replay import replay
from omniagent.runtime_budget import BudgetLimits


def limits(tokens=10):
    return BudgetLimits(wall_time_ms=100, model_tokens=tokens, tool_calls=10, child_agents=10)


def test_concurrent_multi_resource_admission_is_atomic_and_bounded():
    engine = BudgetEngine("run", limits(tokens=10))
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(
            lambda index: engine.admit(engine.run, f"r{index}",
                                       {"model_tokens": 2, "tool_calls": 1}), range(20)))
    assert sum(item.admitted for item in results) == 5
    snapshot = engine.run.snapshot()
    assert snapshot.reserved["model_tokens"] == 10
    assert snapshot.consumed["model_tokens"] == 0


def test_replay_is_stable_and_keeps_committed_result_when_preempted():
    workload = {
        "run_id": "seeded", "limits": limits(tokens=4).to_dict(), "deadline_ms": 8,
        "requests": [
            {"id": "late", "ordinal": 2, "now_ms": 8, "reserve": {"model_tokens": 1}},
            {"id": "committed", "ordinal": 1, "now_ms": 1,
             "reserve": {"model_tokens": 2}, "actual": {"model_tokens": 1},
             "result": {"value": "durable"}, "preempt_after_commit": True},
            {"id": "after", "ordinal": 3, "now_ms": 9, "reserve": {"model_tokens": 1}},
        ],
    }
    first, second = replay(workload), replay(workload)
    assert first == second
    assert first[-1]["committed_results"] == {"committed": {"value": "durable"}}
    assert first[-1]["budget"]["consumed"]["model_tokens"] == 1
    assert first[1]["kind"] == "preempted"
