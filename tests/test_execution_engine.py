import asyncio
import json

import pytest

from omniagent.execution_engine import ExecutionEngine, TaskGraph, TaskState
from omniagent.execution_engine.scenario import render_jsonl


def graph(tasks):
    return TaskGraph.from_dict({"schema_version": 1, "id": "test", "tasks": tasks})


def test_graph_bounds_and_cycle_validation():
    with pytest.raises(ValueError, match="cycle"):
        graph([{"id": "a", "depends_on": ["b"]}, {"id": "b", "depends_on": ["a"]}])
    with pytest.raises(ValueError, match="maximum task count"):
        TaskGraph.from_dict({"schema_version": 1, "id": "large", "tasks": [{"id": "a"}]},
                            max_tasks=0)


def test_retries_failure_propagation_and_bounded_concurrency():
    tasks = graph([
        {"id": "root", "max_attempts": 2},
        {"id": "blocked", "depends_on": ["root"]},
        {"id": "independent"},
    ])
    attempts = {}
    running = 0
    peak = 0

    async def runner(task):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        attempts[task.task_id] = attempts.get(task.task_id, 0) + 1
        await asyncio.sleep(0)
        running -= 1
        if task.task_id == "root" and attempts[task.task_id] == 1:
            raise RuntimeError("transient")
        return task.task_id

    report = asyncio.run(ExecutionEngine(tasks, runner, max_concurrency=2).run())
    states = {item["task_id"]: item["state"] for item in report["outcomes"]}
    assert states == {"root": "succeeded", "blocked": "succeeded", "independent": "succeeded"}
    assert attempts["root"] == 2
    assert peak <= 2
    assert report["status"] == "succeeded"


def test_dependency_failure_and_capability_failure_are_terminal():
    task_graph = graph([
        {"id": "bad"}, {"id": "child", "depends_on": ["bad"]},
        {"id": "protected", "required_capabilities": ["secret"]},
    ])

    async def runner(task):
        if task.task_id == "bad":
            raise RuntimeError("boom")
        return "ok"

    report = asyncio.run(ExecutionEngine(task_graph, runner).run())
    states = {item["task_id"]: TaskState(item["state"]) for item in report["outcomes"]}
    assert states == {"bad": TaskState.FAILED, "child": TaskState.SKIPPED,
                      "protected": TaskState.FAILED}


def test_seeded_jsonl_trace_is_repeatable_and_propagates_failure():
    scenario = {
        "id": "seeded",
        "seed": 417,
        "max_concurrency": 2,
        "tasks": [
            {"id": "a", "max_attempts": 2, "payload": {"fail_attempts": 1}},
            {"id": "b", "depends_on": ["a"]},
            {"id": "c", "payload": {"always_fail": True}},
            {"id": "d", "depends_on": ["c"]},
        ],
    }
    traces = []
    for seed in (scenario["seed"], 91):
        seeded = {**scenario, "seed": seed}
        first = render_jsonl(seeded)
        assert first == render_jsonl(seeded)
        traces.append(first)
    first = traces[0]
    records = [json.loads(line) for line in first.splitlines()]
    summary = records[-1]
    states = {item["task_id"]: item["state"] for item in summary["outcomes"]}
    assert states == {"a": "succeeded", "b": "succeeded", "c": "failed", "d": "skipped"}
    decisions = [event for event in records if event["type"] == "scheduling_decision"]
    assert decisions
    assert all(event["available_slots"] >= 0 for event in decisions)
    assert all(len(event["active_before_dispatch"]) < 2 for event in decisions)
    assert not any(event["task_id"] == "d" for event in decisions)


def test_task_deadline_times_out_and_skips_dependents():
    task_graph = graph([
        {"id": "slow", "deadline_seconds": 0.001},
        {"id": "after", "depends_on": ["slow"]},
    ])

    async def runner(_task):
        await asyncio.sleep(0.05)

    report = asyncio.run(ExecutionEngine(task_graph, runner).run())
    states = {item["task_id"]: item["state"] for item in report["outcomes"]}
    assert states == {"slow": "timed_out", "after": "skipped"}
