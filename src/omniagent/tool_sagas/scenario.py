"""Deterministic crash, duplicate-delivery, compensation, and recovery demonstration."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from omniagent.saga_runtime import Compensation, IdempotencyKey, Saga, SagaLog, SagaStep


def run_scenario(seed: int = 7, directory: str | Path | None = None) -> dict[str, Any]:
    """Run reproducible recovery decisions; seed is recorded for fixture repeatability."""
    temporary = tempfile.TemporaryDirectory() if directory is None else None
    path = Path(directory or temporary.name) / "tool-saga.jsonl"
    saga = Saga("order-demo", (
        SagaStep(
            "reserve", "inventory.reserve", {"sku": "widget"}, IdempotencyKey("reserve-key"),
            Compensation("inventory.release", {"sku": "widget"}),
        ),
        SagaStep("charge", "billing.charge", {"amount": 10},
                 IdempotencyKey("charge-key"), Compensation("billing.refund", {"amount": 10})),
    ))
    log = SagaLog(path)
    log.start(saga, idempotency_key="start-order-demo")
    log.transition("reserve", "executing", idempotency_key="reserve-intent")
    log.transition("reserve", "succeeded", {"reservation": "r-1"},
                   idempotency_key="reserve-result")
    # A redelivered completion with the same key is a no-op.
    log.transition("reserve", "succeeded", {"reservation": "r-1"},
                   idempotency_key="reserve-result")
    log.transition("charge", "executing", idempotency_key="charge-intent")
    log.transition("charge", "succeeded", {"charge": "c-1"}, idempotency_key="charge-result")
    log.begin_compensation(idempotency_key="compensation-start")
    log.transition("charge", "compensating", idempotency_key="refund-intent")
    log.transition("charge", "compensation_failed", {"error": "temporary outage"},
                   idempotency_key="refund-failed")
    plan = log.recovery_actions()
    log.transition("charge", "compensating", idempotency_key="refund-retry-intent")
    log.transition("charge", "compensated", {"refunded": True},
                   idempotency_key="refund-result")
    log.transition("reserve", "compensating", idempotency_key="release-intent")
    log.transition("reserve", "compensated", {"released": True},
                   idempotency_key="release-result")
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    report = {"seed": seed, "events": events, "recovery_plan": plan,
              "final_state": log.replay()}
    if temporary is not None:
        temporary.cleanup()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-tool-saga")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    print(json.dumps(run_scenario(args.seed), sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
