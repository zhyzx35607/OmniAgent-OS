"""Deterministic integration replay for nested budgets and limit decisions."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

from .ledger import Account, BudgetLedger, BudgetPolicy, ReservationRejected


def run_fixture() -> dict[str, object]:
    limits = {
        "tokens": 100,
        "requests": 10,
        "cost_micros": 1000,
        "elapsed_ms": 5000,
        "compute_micros": 2500,
    }
    policy = BudgetPolicy(limits, warning_percent=80, overrun="reject")
    accounts = [
        Account("run", None, limits),
        Account("agent", "run", {**limits, "tokens": 80}),
        Account("worker-a", "agent", {**limits, "tokens": 40}),
        Account("worker-b", "agent", {**limits, "tokens": 40}),
    ]

    def exercise() -> dict[str, object]:
        ledger = BudgetLedger(accounts, policy=policy)

        def reserve(item: tuple[str, int]) -> None:
            execution, tokens = item
            ledger.reserve(execution, f"reservation-{execution}", {"tokens": tokens, "requests": 1})

        # Stable submission order makes the same worker win the shared parent allocation.
        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(reserve, [("worker-a", 40), ("worker-b", 35)]))
        ledger.settle(
            "reservation-worker-a",
            {"tokens": 38, "requests": 1, "elapsed_ms": 40, "compute_micros": 120},
        )
        ledger.release("reservation-worker-b")
        ledger.charge("run", "consume-released-capacity", {"tokens": 62})
        try:
            ledger.reserve("worker-a", "exhausted", {"tokens": 1})
        except ReservationRejected:
            pass
        else:
            raise AssertionError("exhausted parent budget admitted another reservation")
        return ledger.summary()

    first, second = exercise(), exercise()
    encoded_first = json.dumps(first, sort_keys=True, separators=(",", ":"))
    encoded_second = json.dumps(second, sort_keys=True, separators=(",", ":"))
    if encoded_first != encoded_second:
        raise AssertionError("repeated ledger replay produced different summaries")
    return first


def main() -> None:
    print(json.dumps(run_fixture(), sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
