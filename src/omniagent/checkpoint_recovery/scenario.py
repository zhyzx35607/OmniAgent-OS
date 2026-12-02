"""Deterministic crash/restart scenario for checkpoint recovery."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from ..checkpoints import Checkpoint, CheckpointStore, RestoreCoordinator, TaskCheckpoint
from ..checkpoints.core import FORMAT_VERSION, graph_fingerprint, task_fingerprint
from ..orchestration import AgentResult, OrchestrationPlan, Supervisor, TaskSpec, TaskState
from ..trace import EventLedger


def run_scenario(root: str | Path) -> dict[str, Any]:
    """Persist one committed task, simulate process loss, and resume the remaining DAG."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    plan = OrchestrationPlan(
        1,
        "checkpoint-recovery-demo",
        (
            TaskSpec("charge", "billing", input={"amount": 7}),
            TaskSpec("receipt", "mailer", ("charge",), input={"template": "receipt"}),
        ),
    )
    plan.validate()
    ledger = EventLedger(root / "trace.sqlite")
    # This committed event models the durable side effect whose worker died immediately
    # afterward, before it could start the dependent task.
    ledger.append(
        plan.run_id,
        "task.completed",
        0,
        {"task_id": "charge", "output": {"transaction": "tx-001"},
         "tokens": 2, "cost": 1.0, "handoff": {}},
    )
    cursor = ledger.events(plan.run_id)[-1].sequence
    store = CheckpointStore(root / "checkpoints")
    checkpoint_tasks = tuple(
        TaskCheckpoint(
            task.task_id,
            TaskState.PENDING.value,
            task_fingerprint(task),
            tuple(task.depends_on),
        )
        for task in plan.tasks
    )
    checkpoint = store.put(
        Checkpoint(
            FORMAT_VERSION,
            plan.run_id,
            graph_fingerprint(plan),
            checkpoint_tasks,
            event_cursor=cursor,
            state={"outputs": {"charge": {"transaction": "tx-001"}},
                   "committed_tasks": ["charge"]},
            budget_counters={"tokens": 2, "cost": 1.0},
            replay_inputs={"receipt": {"template": "receipt"}},
        )
    )
    calls: list[str] = []

    def billing(_inputs, _dependencies):
        calls.append("charge")
        return AgentResult(True, {"transaction": "duplicate"}, tokens=2, cost=1.0)

    def mailer(_inputs, dependencies):
        calls.append("receipt")
        return AgentResult(True, {"sent_for": dependencies["charge"]["transaction"]}, tokens=1)

    agents = {"billing": billing, "mailer": mailer}
    coordinator = RestoreCoordinator(store, ledger)
    restored = coordinator.restore(checkpoint, plan)
    result = Supervisor(
        plan, agents, ledger.sqlite_path, initial_state=restored.state
    ).run()
    commits = [
        event.payload["task_id"]
        for event in ledger.events(plan.run_id)
        if event.kind == "task.completed"
    ]
    return {
        "checkpoint": checkpoint,
        "calls": calls,
        "committed_tasks": commits,
        "outputs": result["outputs"],
        "tokens": result["tokens"],
        "cost": result["cost"],
        "states": result["states"],
        "recovered": list(restored.recovery.reusable),
        "replay_inputs": restored.state["replay_inputs"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, help="scenario directory (default: temporary)")
    args = parser.parse_args()
    if args.store:
        output = run_scenario(args.store)
    else:
        with tempfile.TemporaryDirectory(prefix="omniagent-recovery-") as directory:
            output = run_scenario(directory)
    print(json.dumps(output, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
