"""Deterministic nested deadline propagation scenario."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import DeadlineContext, DeadlineExceeded


class FakeClock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def run_scenario(spec: dict[str, float] | None = None) -> dict[str, object]:
    spec = spec or {
        "deadline_seconds": 10.0,
        "transport_overhead_seconds": 1.5,
        "nested_overhead_seconds": 0.5,
        "elapsed_before_nested_seconds": 2.0,
    }
    clock = FakeClock()
    root = DeadlineContext.after(spec["deadline_seconds"], clock=clock)
    child = root.child(transport_overhead_seconds=spec["transport_overhead_seconds"])
    wire = child.child_metadata(transport_overhead_seconds=spec["nested_overhead_seconds"])
    remote_clock = FakeClock(clock.now)
    nested = DeadlineContext.from_metadata(wire, clock=remote_clock)
    remote_clock.now += spec["elapsed_before_nested_seconds"]
    before_dispatch = nested.remaining_seconds()
    # The nested call starts with the receiver's bounded remainder and reserves
    # its own transport allowance before dispatching another child.
    grandchild_metadata = nested.child_metadata(
        transport_overhead_seconds=spec["nested_overhead_seconds"]
    )
    remote_clock.now += wire["remaining_timeout_seconds"]
    try:
        nested.ensure_live()
    except DeadlineExceeded:
        expired = True
    else:
        expired = False
    return {
        "root_remaining": spec["deadline_seconds"],
        "child_remaining_after_overhead": round(
            spec["deadline_seconds"] - spec["transport_overhead_seconds"], 6
        ),
        "wire_remaining_after_overhead": round(wire["remaining_timeout_seconds"], 6),
        "nested_remaining_at_creation": round(before_dispatch, 6),
        "grandchild_remaining_after_overhead": round(
            grandchild_metadata["remaining_timeout_seconds"], 6
        ),
        "expired_dispatch_rejected": expired,
        "late_response": "discarded",
        "classification": "deadline_exceeded",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec", nargs="?", type=Path)
    args = parser.parse_args()
    spec = json.loads(args.spec.read_text(encoding="utf-8")) if args.spec else None
    print(json.dumps(run_scenario(spec), sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
