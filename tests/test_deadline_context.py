from __future__ import annotations

import pytest

from omniagent.deadline_runtime import DeadlineContext, DeadlineExceeded, ExpiryClass
from omniagent.deadline_runtime.scenario import run_scenario


def test_deadline_is_monotonic_and_child_reserves_transport_allowance() -> None:
    now = [10.0]

    def clock() -> float:
        return now[0]

    parent = DeadlineContext.after(12.0, clock=clock)
    now[0] = 13.0
    child = parent.child(timeout_seconds=8.0, transport_overhead_seconds=2.0)

    assert parent.remaining_seconds() == 9.0
    assert child.remaining_seconds() == 7.0
    assert child.remaining_metadata(transport_overhead_seconds=1.0) == {
        "remaining_timeout_seconds": 6.0
    }

    now[0] = 20.0
    assert child.expired
    with pytest.raises(DeadlineExceeded):
        child.ensure_live()


def test_child_of_expired_context_is_immediately_expired() -> None:
    now = [0.0]

    def clock() -> float:
        return now[0]

    parent = DeadlineContext.after(1.0, clock=clock)
    now[0] = 1.0
    assert parent.remaining_seconds() == 0.0
    assert parent.child().expired


def test_wire_deadline_rebases_to_receiver_clock_and_reserves_overhead() -> None:
    sender_now = [20.0]
    sender = DeadlineContext.after(8.0, clock=lambda: sender_now[0])
    sender_now[0] += 2.0
    metadata = sender.remaining_metadata(transport_overhead_seconds=1.5)

    receiver_now = [900.0]
    received = DeadlineContext.from_metadata(metadata, clock=lambda: receiver_now[0])
    assert received.remaining_seconds() == 4.5
    receiver_now[0] += 4.5
    assert received.expired


def test_nested_metadata_reserves_each_hop_and_scenario_is_deterministic() -> None:
    now = [5.0]
    root = DeadlineContext.after(10.0, clock=lambda: now[0])
    first = root.child(transport_overhead_seconds=1.0)
    first_wire = first.child_metadata(transport_overhead_seconds=0.5)
    assert first_wire == {"remaining_timeout_seconds": 8.5}

    receiver = DeadlineContext.from_metadata(first_wire, clock=lambda: now[0] + 500)
    nested_wire = receiver.child_metadata(transport_overhead_seconds=1.5)
    assert nested_wire == {"remaining_timeout_seconds": 7.0}
    assert ExpiryClass.DEADLINE.value != ExpiryClass.BUDGET.value
    assert ExpiryClass.DEADLINE.value != ExpiryClass.CANCELLED.value
    assert run_scenario() == run_scenario()


@pytest.mark.parametrize("value", [float("inf"), float("nan")])
def test_deadline_rejects_non_finite_values(value: float) -> None:
    with pytest.raises(ValueError):
        DeadlineContext.after(value)
    with pytest.raises(ValueError):
        DeadlineContext(value)


@pytest.mark.parametrize("value", [-1.0, True])
def test_timeout_rejects_invalid_durations(value: float) -> None:
    with pytest.raises((TypeError, ValueError)):
        DeadlineContext.after(value)
