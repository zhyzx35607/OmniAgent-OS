"""Checkpointable deterministic directed cyclic graph state machine."""

from __future__ import annotations

import hashlib
import json
import random
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .trace import EventLedger

NodeFn = Callable[[dict[str, Any], random.Random], dict[str, Any] | None]


@dataclass
class Node:
    name: str
    run: NodeFn
    next: list[str] = field(default_factory=list)


class GraphRuntime:
    def __init__(self, nodes: list[Node], start: str, ledger: EventLedger | None = None):
        self.nodes = {node.name: node for node in nodes}
        if start not in self.nodes:
            raise ValueError(f"unknown start node: {start}")
        for node in nodes:
            unknown = set(node.next) - self.nodes.keys()
            if unknown:
                raise ValueError(f"{node.name} has unknown edges: {sorted(unknown)}")
        self.start, self.ledger = start, ledger

    def run(
        self,
        state: dict[str, Any] | None = None,
        *,
        seed: int = 0,
        run_id: str | None = None,
        max_steps: int = 1000,
        checkpoint: dict[str, Any] | None = None,
        pause_after: int | None = None,
    ) -> dict[str, Any]:
        rid = run_id or str(uuid.uuid4())
        data = dict(checkpoint["state"] if checkpoint else (state or {}))
        current = checkpoint["current"] if checkpoint else self.start
        rng = random.Random(seed)
        if checkpoint:
            rng.setstate(_tuple_tree(checkpoint["rng_state"]))
        steps = 0
        total_steps = checkpoint["steps"] if checkpoint else 0
        history = list(checkpoint["history"]) if checkpoint else []
        if checkpoint:
            for name in history:
                self.nodes[name]
        while current is not None and total_steps < max_steps:
            before = json.loads(json.dumps(data, sort_keys=True))
            result = self.nodes[current].run(data, rng)
            if result is not None:
                data = result
            steps += 1
            total_steps += 1
            history.append(current)
            self._event(
                rid,
                "node.completed",
                {"node": current, "input": before, "state": data, "step": total_steps},
            )
            if pause_after is not None and steps >= pause_after:
                return {
                    "status": "paused",
                    "state": data,
                    "checkpoint": self.checkpoint(data, current, rng, total_steps, history),
                    "run_id": rid,
                }
            next_nodes = self.nodes[current].next
            current = next_nodes[0] if next_nodes else None
        status = "completed" if current is None else "step_limit"
        self._event(rid, "run." + status, {"steps": total_steps, "state": data})
        return {"status": status, "state": data, "steps": total_steps, "run_id": rid}

    @staticmethod
    def checkpoint(
        state: dict[str, Any], current: str, rng: random.Random, steps: int, history: list[str]
    ) -> dict[str, Any]:
        return {
            "state": state,
            "current": current,
            "rng_state": rng.getstate(),
            "steps": steps,
            "history": history,
        }

    def fork(
        self, checkpoint: dict[str, Any], *, state_patch: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        forked = json.loads(json.dumps(checkpoint))
        forked["state"].update(state_patch or {})
        return forked

    def replay(self, events: list[dict[str, Any]], *, seed: int = 0) -> list[dict[str, Any]]:
        if not events:
            return []
        expected = [
            event["payload"] if "payload" in event else event
            for event in events
            if event.get("kind") == "node.completed" or "payload" in event
        ]
        state = json.loads(json.dumps(expected[0]["input"], sort_keys=True))
        rng = random.Random(seed)
        mismatches = []
        for index, item in enumerate(expected):
            node_name = item["node"]
            actual_input = json.loads(json.dumps(state, sort_keys=True))
            result = self.nodes[node_name].run(state, rng)
            if result is not None:
                state = result
            state = json.loads(json.dumps(state, sort_keys=True))
            actual = {
                "node": node_name,
                "input": actual_input,
                "state": state,
                "step": item["step"],
            }
            if actual != item:
                mismatches.append({"index": index, "expected": item, "actual": actual})
        return mismatches

    def _event(self, run_id: str, kind: str, payload: dict[str, Any]) -> None:
        if self.ledger:
            self.ledger.append(run_id, kind, time.time(), payload)


def deterministic_seed(value: str) -> int:
    return int.from_bytes(hashlib.sha256(value.encode()).digest()[:8], "big")


def _tuple_tree(value: Any) -> Any:
    return tuple(_tuple_tree(item) for item in value) if isinstance(value, list) else value
