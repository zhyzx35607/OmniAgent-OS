"""Replay JSONL graph and task events into deterministic execution reports."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from .engine import CancellationPolicy, ExecutionCoordinator, FailurePolicy
from .model import TaskGraph


def replay_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    if not events or events[0].get("type") != "graph":
        raise ValueError("JSONL replay must start with a graph event")
    graph = TaskGraph.from_dict(events[0].get("graph", {}))
    completions: dict[str, tuple[str, Any]] = {}
    cancelled: set[str] = set()
    failure_policy = FailurePolicy.CONTINUE_INDEPENDENT
    cancellation_policy = CancellationPolicy.PROPAGATE
    max_concurrency = 4
    for event in events[1:]:
        kind = event.get("type")
        if kind == "config":
            max_concurrency = event.get("max_concurrency", max_concurrency)
            failure_policy = FailurePolicy(event.get("failure_policy", failure_policy))
            cancellation_policy = CancellationPolicy(
                event.get("cancellation_policy", cancellation_policy))
        elif kind == "result":
            node_id = event.get("node_id")
            state = event.get("state")
            if node_id in completions or state not in {"succeeded", "failed"}:
                raise ValueError(
                    "result event must contain a unique node and terminal result state"
                )
            completions[node_id] = (state, event.get("result", event.get("error")))
        elif kind == "cancel":
            cancelled.add(event.get("node_id"))
        else:
            raise ValueError(f"unknown task event type: {kind}")

    async def run() -> dict[str, Any]:
        coordinator: ExecutionCoordinator

        async def runner(node):
            if node.node_id in cancelled:
                coordinator.cancel()
                raise asyncio.CancelledError
            state, value = completions.get(node.node_id, ("succeeded", None))
            if state == "failed":
                raise RuntimeError(str(value))
            return value

        coordinator = ExecutionCoordinator(graph, runner, max_concurrency=max_concurrency,
                                           failure_policy=failure_policy,
                                           cancellation_policy=cancellation_policy)
        for node_id in sorted(cancelled):
            coordinator.cancel(node_id)
        return await coordinator.run()

    return asyncio.run(run())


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
