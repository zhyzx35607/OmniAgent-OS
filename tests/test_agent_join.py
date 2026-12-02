import itertools

import pytest

from omniagent.agent_join import (
    AgentJoin,
    Branch,
    BranchState,
    JoinPolicy,
    join_orchestration_results,
)
from omniagent.orchestration import AgentResult, OrchestrationPlan, TaskSpec


def test_collect_all_is_stable_across_completion_permutations():
    branches = [Branch(name) for name in ("a", "b", "c")]
    outputs = []
    for order in itertools.permutations(("a", "b", "c")):
        join = AgentJoin(branches, policy=JoinPolicy.COLLECT_ALL)
        for branch_id in order:
            join.record(branch_id, BranchState.SUCCEEDED, output=branch_id.upper())
        result = join.result()
        assert result is not None
        outputs.append(result.outputs)
    assert len(set(outputs)) == 1
    assert outputs[0] == (("a", "A"), ("b", "B"), ("c", "C"))


def test_dependencies_policies_and_partial_failure():
    join = AgentJoin([Branch("root"), Branch("child", ("root",)), Branch("other")],
                     policy=JoinPolicy.ALL_SUCCESS)
    with pytest.raises(ValueError, match="dependencies"):
        join.record("child", BranchState.SUCCEEDED)
    join.record("root", BranchState.SUCCEEDED, output=1)
    join.record("child", BranchState.FAILED, error="broken")
    result = join.result()
    assert result is not None and result.status == "failed" and result.partial
    assert result.outputs == (("root", 1),)
    assert result.outcomes[-1].state == BranchState.CANCELLED


def test_quorum_cancellation_timeout_and_orchestration_adapter():
    branches = [Branch(name) for name in ("a", "b", "c")]
    quorum = AgentJoin(branches, policy=JoinPolicy.QUORUM, quorum=2)
    quorum.record("b", BranchState.SUCCEEDED, output=2)
    quorum.record("a", BranchState.SUCCEEDED, output=1)
    assert quorum.result().outputs == (("a", 1), ("b", 2))

    cancelled = AgentJoin(branches, policy=JoinPolicy.COLLECT_ALL)
    cancelled.record("a", BranchState.CANCELLED)
    cancelled.cancel_pending()
    assert cancelled.result().partial

    timed = AgentJoin([Branch("only")], timeout_seconds=0)
    assert timed.result().outcomes[0].state == BranchState.TIMED_OUT

    plan = OrchestrationPlan(1, "r", (TaskSpec("a", "agent"), TaskSpec("b", "agent")))
    adapted = join_orchestration_results(plan, {
        "a": AgentResult(True, {"n": 1}), "b": AgentResult(False, error={"type": "failure"})
    })
    assert adapted.status == "failed" and adapted.outputs == (("a", {"n": 1}),)
