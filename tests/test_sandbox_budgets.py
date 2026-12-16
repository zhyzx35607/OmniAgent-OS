import json
import time

import pytest

from omniagent.sandbox_budgets import (
    BudgetExhausted,
    BudgetLimits,
    BudgetPolicy,
    TerminationReason,
    execute_tool,
)


def policy(**limits):
    return BudgetPolicy(
        "run-1",
        BudgetLimits(
            **{
                "cpu_time_ms": 100,
                "memory_bytes": 1_000_000,
                "output_bytes": 16,
                "wall_time_ms": 100,
                **limits,
            }
        ),
    )


def test_tool_inherits_tightest_run_limits_and_caps_output():
    tool = policy(output_bytes=12, wall_time_ms=10_000).for_tool(
        "tool-1", BudgetLimits(50, 2_000_000, 4, 5_000)
    )
    assert tool.limits == BudgetLimits(50, 1_000_000, 4, 5_000)
    with pytest.raises(BudgetExhausted) as caught:
        execute_tool(tool, lambda write: write(b"12345"))
    assert caught.value.reason is TerminationReason.OUTPUT_LIMIT
    assert caught.value.event.to_dict()["run_id"] == "run-1"
    assert caught.value.event.usage["output_bytes"] == 4


def test_wall_and_worker_reported_cpu_and_memory_have_stable_reasons():
    tool = policy(wall_time_ms=5).for_tool("slow")
    with pytest.raises(BudgetExhausted) as caught:
        execute_tool(tool, lambda write: time.sleep(0.02))
    assert caught.value.reason is TerminationReason.WALL_LIMIT
    with pytest.raises(BudgetExhausted) as caught:
        execute_tool(policy(cpu_time_ms=1).for_tool("cpu"), lambda write: None, cpu_time_ms=2)
    assert caught.value.reason is TerminationReason.CPU_LIMIT
    with pytest.raises(BudgetExhausted) as caught:
        execute_tool(policy(memory_bytes=4).for_tool("memory"), lambda write: None, memory_bytes=5)
    assert caught.value.reason is TerminationReason.MEMORY_LIMIT


def test_zero_wall_limit_is_unbounded():
    tool = policy(wall_time_ms=0).for_tool("unbounded-wall")
    result = execute_tool(tool, lambda write: "complete")
    assert result.value == "complete"


def test_cpu_is_enforced_at_execution_boundary():
    tool = policy(cpu_time_ms=1, wall_time_ms=10000).for_tool("cpu-bound")

    def burn_cpu(write):
        while True:
            pass

    with pytest.raises(BudgetExhausted) as caught:
        execute_tool(tool, burn_cpu)
    assert caught.value.reason is TerminationReason.CPU_LIMIT


def test_memory_is_enforced_at_execution_boundary():
    tool = policy(memory_bytes=64 * 1024 * 1024, wall_time_ms=3000).for_tool("memory-bound")
    with pytest.raises(BudgetExhausted) as caught:
        execute_tool(tool, lambda write: bytearray(256 * 1024 * 1024))
    assert caught.value.reason is TerminationReason.MEMORY_LIMIT


def test_seeded_jsonl_replay_is_byte_stable_and_reports_limit_classification(tmp_path):
    from omniagent.sandbox_budgets.replay import replay_jsonl

    workload = {
        "seed": 17,
        "run": {"run_id": "r", "limits": policy().limits.to_dict()},
        "tools": [
            {"tool_id": "output", "usage": {"output_bytes": 20}},
            {"tool_id": "cpu", "usage": {"cpu_time_ms": 101}},
            {"tool_id": "memory", "usage": {"memory_bytes": 1_000_001}},
            {"tool_id": "wall", "usage": {"wall_time_ms": 101}},
        ],
    }
    path = tmp_path / "workload.jsonl"
    path.write_text(json.dumps(workload) + "\n", encoding="utf-8")
    first, second = replay_jsonl(path), replay_jsonl(path)
    assert first.encode() == second.encode()
    rows = [json.loads(line) for line in first.splitlines()]
    reasons = {row["tool_id"]: row["termination_reason"] for row in rows}
    assert reasons == {
        "output": "output_limit_exceeded",
        "cpu": "cpu_limit_exceeded",
        "memory": "memory_limit_exceeded",
        "wall": "wall_clock_limit_exceeded",
    }
    output_row = next(row for row in rows if row["tool_id"] == "output")
    assert output_row["usage"]["output_bytes"] == 16
