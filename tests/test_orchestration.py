import json

import pytest

from omniagent.orchestration import AgentResult, OrchestrationPlan, Supervisor, TaskSpec, load_plan


def test_cycle_diagnostic_and_stable_ready(tmp_path):
    plan = OrchestrationPlan(1, "r", (TaskSpec("b", "a"), TaskSpec("a", "a")), 2)
    plan.validate()
    assert plan.ready({"a": "pending", "b": "pending"}) == ["a", "b"]
    cycle = OrchestrationPlan(1, "r", (TaskSpec("a", "x", ("b",)),
                                        TaskSpec("b", "x", ("a",))))
    with pytest.raises(ValueError, match="cycle"):
        cycle.validate()


def test_resume_retry_failure_and_budget(tmp_path):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"version": 1, "run_id": "r", "max_concurrency": 1,
        "max_tokens": 1, "tasks": [{"task_id": "a", "agent": "x", "max_attempts": 2},
        {"task_id": "b", "agent": "x", "depends_on": ["a"]}]}))
    plan = load_plan(path)
    calls = {"a": 0}

    def agent(inputs, deps):
        if not deps:
            calls["a"] += 1
            if calls["a"] == 1:
                raise RuntimeError("injected")
        return AgentResult(True, {"done": True}, tokens=2)

    first = Supervisor(plan, {"x": agent}, tmp_path / "run.sqlite").run()
    assert first["execution_order"] == ["a", "a"]
    assert first["states"]["b"] == "pending" and first["budget_exhausted"]
    resumed_plan = OrchestrationPlan(1, "r", plan.tasks, max_concurrency=1, max_tokens=4)
    resumed = Supervisor(resumed_plan, {"x": agent}, tmp_path / "run.sqlite").run()
    assert resumed["states"]["a"] == "succeeded"
    assert resumed["states"]["b"] == "succeeded"
