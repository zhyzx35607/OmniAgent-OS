"""Inspect a checkpoint and emit a deterministic recovery decision report."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from ..artifact_store import FileArtifactStore
from ..checkpoints import CheckpointStore, RestoreCoordinator
from ..orchestration import OrchestrationPlan, TaskSpec
from ..trace import EventLedger
from .coordinator import CausalRecoveryCoordinator
from .ledger_store import CausalLedgerStore


def _plan(path: Path) -> OrchestrationPlan:
    value: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or set(value) != {"version", "run_id", "tasks"}:
        raise ValueError("invalid plan document")
    tasks = tuple(
        TaskSpec(item["task_id"], item["agent"], tuple(item.get("depends_on", ())),
                 item.get("input", {}), item.get("max_attempts", 1), item.get("cost", 0))
        for item in value["tasks"]
    )
    result = OrchestrationPlan(value["version"], value["run_id"], tasks)
    result.validate()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("digest")
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    ledger_group = parser.add_mutually_exclusive_group(required=True)
    ledger_group.add_argument("--events", type=Path)
    ledger_group.add_argument("--causal-ledger", type=Path)
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    try:
        plan = _plan(args.plan)
        checkpoint_store = CheckpointStore(args.store)
        if args.causal_ledger:
            artifact_store = FileArtifactStore(args.artifacts) if args.artifacts else None
            report = CausalRecoveryCoordinator(
                checkpoint_store,
                CausalLedgerStore(args.causal_ledger),
                artifact_store,
            ).report(args.digest, plan)
        else:
            restored = RestoreCoordinator(
                checkpoint_store, EventLedger(args.events)
            ).restore(args.digest, plan)
            report = {
                "accepted": True,
                "recovery": restored.recovery.to_dict(),
                "replayed_events": restored.replayed_events,
                "diagnostics": list(restored.diagnostics),
            }
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        report = {"accepted": False, "diagnostics": [str(error)]}
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
