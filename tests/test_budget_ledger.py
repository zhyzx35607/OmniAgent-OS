import pytest

from omniagent.budget_ledger import Account, BudgetLedger, BudgetPolicy, ReservationRejected


def accounts():
    return [
        Account("run", None, {"tokens": 100, "requests": 10, "cost_micros": 1000}),
        Account("agent", "run", {"tokens": 80, "requests": 8, "cost_micros": 800}),
        Account("tool", "agent", {"tokens": 50, "requests": 4, "cost_micros": 500}),
    ]


def test_nested_reservation_settlement_idempotency_and_replay(tmp_path):
    ledger = BudgetLedger(accounts())
    reservation = ledger.reserve(
        "tool", "call-1", {"tokens": 20, "requests": 1, "cost_micros": 100}
    )
    assert (
        ledger.reserve("tool", "call-1", {"tokens": 20, "requests": 1, "cost_micros": 100})
        == reservation
    )
    settled = ledger.settle("call-1", {"tokens": 25, "requests": 1, "cost_micros": 120})
    assert settled.detail == "estimate_exceeded:tokens,cost_micros"
    assert ledger.settle("call-1", {"tokens": 25, "requests": 1, "cost_micros": 120}) == settled
    with pytest.raises(ValueError, match="already completed"):
        ledger.settle("call-1", {"tokens": 25})
    replayed = BudgetLedger.replay(accounts(), ledger.entries)
    assert replayed.summary() == ledger.summary()
    path = tmp_path / "entries.jsonl"
    ledger.write_jsonl(path)
    assert len(path.read_text().splitlines()) == 2
    assert replayed.summary()["attribution"]["run"]["spent"]["tokens"] == 25


def test_atomic_over_budget_rejection_is_attributed_and_replayable():
    ledger = BudgetLedger(accounts())
    ledger.reserve("tool", "one", {"tokens": 45, "requests": 1, "cost_micros": 0})
    with pytest.raises(ReservationRejected) as rejected:
        ledger.reserve("tool", "two", {"tokens": 10, "requests": 1, "cost_micros": 0})
    assert rejected.value.account_id == "tool"
    assert ledger.summary()["attribution"]["run"]["reserved"]["tokens"] == 45
    replayed = BudgetLedger.replay(accounts(), ledger.entries)
    assert replayed.summary() == ledger.summary()
    assert len(replayed.summary()["rejected_reservations"]) == 1


def test_release_and_adjustment_accounting():
    ledger = BudgetLedger(accounts())
    ledger.reserve("agent", "work", {"tokens": 10, "requests": 1, "cost_micros": 5})
    ledger.release("work")
    ledger.adjust("agent", "correction-1", {"tokens": 2}, "late usage")
    state = ledger.summary()["attribution"]["run"]
    assert state["reserved"]["tokens"] == 0
    assert state["spent"]["tokens"] == 2


def test_multiresource_charge_policy_and_jsonl_roundtrip(tmp_path):
    limits = {
        "tokens": 100,
        "requests": 10,
        "cost_micros": 500,
        "elapsed_ms": 1000,
        "compute_micros": 900,
    }
    policy = BudgetPolicy(limits, warning_percent=75, overrun="reject")
    ledger = BudgetLedger([Account("run", None, limits)], policy=policy)
    ledger.charge("run", "c1", {"tokens": 75, "elapsed_ms": 30})
    assert ledger.summary()["attribution"]["run"]["warnings"] == ["tokens"]
    with pytest.raises(ReservationRejected):
        ledger.charge("run", "c2", {"tokens": 26})
    path = tmp_path / "ledger.jsonl"
    ledger.write_jsonl(path)
    replay = BudgetLedger.read_jsonl([Account("run", None, limits)], path, policy=policy)
    assert replay.summary() == ledger.summary()


def test_concurrent_charge_order_is_auditable_and_repeatable():
    from concurrent.futures import ThreadPoolExecutor

    def run():
        ledger = BudgetLedger([Account("run", None, {"tokens": 100})])

        def charge(index):
            return ledger.charge("run", f"charge-{index:02}", {"tokens": 1})

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(charge, range(20)))
        return ledger.summary()

    first = run()
    second = run()
    assert first == second
    assert [entry["sequence"] for entry in first["entries"]] == list(range(1, 21))
