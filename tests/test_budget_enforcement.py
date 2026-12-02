import asyncio
from concurrent.futures import ThreadPoolExecutor

from omniagent.budget_enforcement import BudgetEngine, BudgetPolicy, ExhaustionReason
from omniagent.budget_enforcement.replay import replay, replay_jsonl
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


def test_settlement_adjusts_actual_usage_atomically_within_limit():
    engine = BudgetEngine("run", limits(tokens=5))
    engine.admit(engine.run, "underestimated", {"model_tokens": 2})
    engine.run.settle("underestimated", {"model_tokens": 4})
    snapshot = engine.run.snapshot()
    assert snapshot.consumed["model_tokens"] == 4
    assert snapshot.reserved["model_tokens"] == 0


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


def test_policy_and_cooperative_preemption_preserve_committed_results():
    engine = BudgetEngine("run", BudgetPolicy(limits(tokens=2), deadline_ns=10_500_000))
    rejected = engine.admit(engine.run, "too-large", {"model_tokens": 3}, now_ms=10)
    assert rejected.reason is ExhaustionReason.LIMIT_EXCEEDED
    assert engine.checkpoint(now_ms=10)
    accepted = engine.admit(engine.run, "held", {"model_tokens": 2}, now_ms=10)
    assert accepted.admitted
    engine.commit_result("durable", {"value": 7})
    engine.cancel("test-preemption")
    assert engine.committed_results == {"durable": {"value": 7}}
    assert not engine.checkpoint()

    async def run_preempted_tool():
        async_engine = BudgetEngine("async-run", limits())

        async def tool():
            async_engine.cancel("tool-preemption")
            await asyncio.sleep(1)

        await async_engine.execute_async(tool)

    try:
        asyncio.run(run_preempted_tool())
    except RuntimeError as error:
        assert "run preempted" in str(error)
    else:
        raise AssertionError("cancelled tool was not preempted")


def test_replay_jsonl_is_byte_stable_and_reports_all_accounting(tmp_path):
    workload = {
        "run_id": "seeded",
        "limits": limits(tokens=4).to_dict(),
        "requests": [
            {"id": "a", "ordinal": 0, "reserve": {"model_tokens": 3},
             "actual": {"model_tokens": 2}},
            {"id": "b", "ordinal": 1, "reserve": {"model_tokens": 3}},
        ],
    }
    path = tmp_path / "workload.jsonl"
    import json

    path.write_text(json.dumps(workload) + "\n", encoding="utf-8")
    first, second = replay_jsonl(path), replay_jsonl(path)
    assert first.encode() == second.encode()
    summary = json.loads(first.splitlines()[-1])
    assert summary["budget"]["consumed"]["model_tokens"] == 2
    assert summary["budget"]["reserved"]["model_tokens"] == 0
    assert summary["committed_results"] == {}
