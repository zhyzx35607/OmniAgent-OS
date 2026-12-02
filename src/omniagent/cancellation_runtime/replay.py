"""Deterministic replay of versioned cancellation JSONL event streams."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .core import CancellationReason, CancellationToken


def replay_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    if not events or events[0].get("version") != 1 or events[0].get("type") != "header":
        raise ValueError("replay must start with a version 1 header")
    tokens: dict[str, CancellationToken] = {"run": CancellationToken()}
    states: dict[str, str] = {"run": "running"}
    order: list[dict[str, Any]] = []
    races: list[dict[str, str]] = []
    orphaned: list[str] = []
    for index, event in enumerate(events[1:], 2):
        kind = event.get("type")
        identifier = event.get("id")
        if not isinstance(identifier, str) or not identifier:
            raise ValueError(f"event {index} requires a non-empty id")
        if kind in {"task.start", "tool.start"}:
            parent = event.get("parent", "run")
            if identifier in tokens or parent not in tokens:
                raise ValueError(f"invalid task parent or duplicate id in event {index}")
            tokens[identifier] = tokens[parent].child()
            states[identifier] = "running"
            order.append({"sequence": index - 1, "event": kind, "id": identifier,
                          "parent": parent, "state": "running"})
        elif kind in {"cancel", "deadline", "complete"}:
            if identifier not in tokens:
                raise ValueError(f"unknown cancellation target in event {index}")
            previous = states[identifier]
            if kind in {"cancel", "deadline"}:
                try:
                    reason = (CancellationReason.DEADLINE if kind == "deadline"
                              else CancellationReason(event["reason"] or "requested"))
                except (KeyError, ValueError) as error:
                    raise ValueError(f"invalid cancellation reason in event {index}") from error
                tokens[identifier].cancel(reason, str(event.get("detail", "")))
                # Preserve insertion order (parent before descendants) so the
                # propagation trace is stable and reflects the token tree.
                for descendant, token in tokens.items():
                    if states[descendant] == "running" and token.cancellation is not None:
                        states[descendant] = "cancelled"
                        if descendant != identifier:
                            order.append({"sequence": index - 1, "event": "propagate",
                                          "id": descendant, "parent": identifier,
                                          "reason": token.cancellation.reason.value})
            elif previous == "running":
                states[identifier] = "completed"
            if previous in {"completed", "cancelled"}:
                races.append({"id": identifier, "winner": previous, "late_event": kind})
                if kind == "complete" and previous == "cancelled":
                    orphaned.append(identifier)
            order.append({"sequence": index - 1, "event": kind, "id": identifier,
                          "state": states[identifier]})
        else:
            raise ValueError(f"unknown event type in event {index}: {kind}")
    for identifier, token in tokens.items():
        cancellation = token.cancellation
        if cancellation is not None and states[identifier] == "running":
            states[identifier] = "cancelled"
    return {"version": 1, "propagation_order": order, "states": states,
            "completion_races": races, "orphaned_work": sorted(set(orphaned))}


def replay_jsonl(path: str | Path) -> dict[str, Any]:
    events = []
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"invalid JSON on line {line_number}") from error
        if not isinstance(event, dict):
            raise ValueError(f"event on line {line_number} must be an object")
        events.append(event)
    return replay_events(events)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    args = parser.parse_args()
    print(json.dumps(replay_jsonl(args.events), sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
