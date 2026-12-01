from __future__ import annotations

import pytest

from omniagent.deadline_runtime import DeadlineContext, DeadlineExceeded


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


@pytest.mark.parametrize("value", [-1.0, True])
def test_timeout_rejects_invalid_durations(value: float) -> None:
    with pytest.raises((TypeError, ValueError)):
        DeadlineContext.after(value)
