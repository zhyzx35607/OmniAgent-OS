"""Seeded fan-out replay for join policy and ordering verification."""

from __future__ import annotations

import argparse
import json
import random

from .core import AgentJoin, Branch, BranchState, JoinPolicy


def run_replay(seed: int = 73) -> dict[str, object]:
    branches = [Branch(branch_id) for branch_id in ("agent-a", "agent-b", "agent-c")]
    order = [branch.branch_id for branch in branches]
    random.Random(seed).shuffle(order)
    join = AgentJoin(branches, policy=JoinPolicy.COLLECT_ALL)
    for branch_id in order:
        join.record(branch_id, BranchState.SUCCEEDED, output={"value": branch_id})
    aggregate = join.result()

    quorum = AgentJoin(branches, policy=JoinPolicy.QUORUM, quorum=2)
    quorum.record("agent-b", BranchState.SUCCEEDED, output=2)
    quorum.record("agent-a", BranchState.SUCCEEDED, output=1)
    quorum_result = quorum.result()

    cancelled = AgentJoin(branches, policy=JoinPolicy.COLLECT_ALL)
    cancelled.record("agent-a", BranchState.CANCELLED)
    cancelled.cancel_pending()
    cancellation_result = cancelled.result()

    failed = AgentJoin(branches, policy=JoinPolicy.ALL_SUCCESS)
    failed.record("agent-a", BranchState.FAILED, error="injected failure")
    failure_result = failed.result()
    assert aggregate and quorum_result and cancellation_result and failure_result
    return {"seed": seed, "completion_order": order,
            "aggregation": aggregate.to_dict(), "quorum": quorum_result.to_dict(),
            "cancellation": cancellation_result.to_dict(), "failure": failure_result.to_dict()}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=73)
    args = parser.parse_args()
    print(json.dumps(run_replay(args.seed), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
