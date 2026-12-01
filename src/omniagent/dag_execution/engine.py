"""Async dependency-aware task execution."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .model import TaskGraph, TaskNode


class NodeState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class FailurePolicy(StrEnum):
    FAIL_FAST = "fail_fast"
    CONTINUE_INDEPENDENT = "continue_independent"


class CancellationPolicy(StrEnum):
    PROPAGATE = "propagate"
    CONTINUE_INDEPENDENT = "continue_independent"


@dataclass(frozen=True)
class NodeOutcome:
    node_id: str
    state: NodeState
    result: Any = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"node_id": self.node_id, "state": self.state.value, "result": self.result,
                "error": self.error}


Runner = Callable[[TaskNode], Any | Awaitable[Any]]


class ExecutionCoordinator:
    def __init__(self, graph: TaskGraph, runner: Runner, *, max_concurrency: int = 4,
                 failure_policy: FailurePolicy = FailurePolicy.CONTINUE_INDEPENDENT,
                 cancellation_policy: CancellationPolicy = CancellationPolicy.PROPAGATE):
        graph.validate()
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")
        self.graph = graph
        self.runner = runner
        self.max_concurrency = max_concurrency
        self.failure_policy = FailurePolicy(failure_policy)
        self.cancellation_policy = CancellationPolicy(cancellation_policy)
        self.outcomes: dict[str, NodeOutcome] = {
            node.node_id: NodeOutcome(node.node_id, NodeState.QUEUED) for node in graph.nodes
        }
        self.decisions: list[dict[str, str]] = []
        self._nodes = {node.node_id: node for node in graph.nodes}
        self._cancel_requested = False

    def cancel(self, node_id: str | None = None) -> None:
        if node_id is None:
            self._cancel_requested = True
            return
        if node_id not in self.outcomes:
            raise ValueError(f"cannot cancel unknown node {node_id!r}")
        if self.outcomes[node_id].state == NodeState.QUEUED:
            self._transition(node_id, NodeState.CANCELLED, "explicit_cancellation")
        elif self.outcomes[node_id].state == NodeState.RUNNING:
            for task, active_node in self._active_tasks.items():
                if active_node == node_id:
                    task.cancel()

    async def run(self) -> dict[str, Any]:
        active: dict[asyncio.Task[Any], str] = {}
        self._active_tasks = active
        ordered = self.graph.topological_order()
        while any(outcome.state in {NodeState.QUEUED, NodeState.RUNNING}
                  for outcome in self.outcomes.values()):
            self._resolve_unlaunchable()
            if self._cancel_requested:
                for node_id, outcome in list(self.outcomes.items()):
                    if outcome.state == NodeState.QUEUED:
                        self._transition(node_id, NodeState.CANCELLED, "execution_cancelled")
                for task in active:
                    task.cancel()
            capacity = self.max_concurrency - len(active)
            if not self._cancel_requested and capacity:
                for node_id in ordered:
                    if capacity == 0:
                        break
                    if self.outcomes[node_id].state != NodeState.QUEUED:
                        continue
                    node = self._nodes[node_id]
                    if all(self.outcomes[dependency].state == NodeState.SUCCEEDED
                           for dependency in node.depends_on):
                        self._transition(node_id, NodeState.RUNNING, "dependencies_succeeded")
                        task = asyncio.create_task(self._execute(node))
                        active[task] = node_id
                        capacity -= 1
            if not active:
                if all(outcome.state not in {NodeState.QUEUED, NodeState.RUNNING}
                       for outcome in self.outcomes.values()):
                    break
                raise RuntimeError("scheduler reached an impossible unresolved state")
            done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            for task in sorted(done, key=lambda item: active[item]):
                node_id = active.pop(task)
                try:
                    result = task.result()
                except asyncio.CancelledError:
                    self._transition(node_id, NodeState.CANCELLED, "execution_cancelled")
                except Exception as error:
                    self.outcomes[node_id] = NodeOutcome(node_id, NodeState.FAILED,
                                                        error=f"{type(error).__name__}: {error}")
                    self.decisions.append({"node_id": node_id, "decision": "failed"})
                else:
                    self.outcomes[node_id] = NodeOutcome(
                        node_id, NodeState.SUCCEEDED, result=result
                    )
                    self.decisions.append({"node_id": node_id, "decision": "succeeded"})
        states = [outcome.state for outcome in self.outcomes.values()]
        return {"schema_version": 1, "graph_id": self.graph.graph_id,
                "outcomes": [self.outcomes[node_id].to_dict() for node_id in ordered],
                "scheduling": self.decisions,
                "summary": {state.value: states.count(state) for state in NodeState},
                "status": ("failed" if NodeState.FAILED in states else
                           "cancelled" if NodeState.CANCELLED in states else "succeeded")}

    async def _execute(self, node: TaskNode) -> Any:
        result = self.runner(node)
        return await result if asyncio.iscoroutine(result) else result

    def _resolve_unlaunchable(self) -> None:
        changed = True
        while changed:
            changed = False
            for node_id in self.graph.topological_order():
                if self.outcomes[node_id].state != NodeState.QUEUED:
                    continue
                prerequisites = [self.outcomes[item].state
                                 for item in self._nodes[node_id].depends_on]
                if any(state in {NodeState.FAILED, NodeState.SKIPPED, NodeState.CANCELLED}
                       for state in prerequisites):
                    self._transition(node_id, NodeState.SKIPPED, "prerequisite_unusable")
                    changed = True
                elif (self.failure_policy == FailurePolicy.FAIL_FAST and
                      any(outcome.state == NodeState.FAILED for outcome in self.outcomes.values())):
                    self._transition(node_id, NodeState.SKIPPED, "fail_fast")
                    changed = True
                elif (self.cancellation_policy == CancellationPolicy.PROPAGATE and
                      any(self.outcomes[dependency].state == NodeState.CANCELLED
                          for dependency in self._nodes[node_id].depends_on)):
                    self._transition(node_id, NodeState.SKIPPED, "cancellation_propagated")
                    changed = True

    def _transition(self, node_id: str, state: NodeState, decision: str) -> None:
        self.outcomes[node_id] = NodeOutcome(node_id, state)
        self.decisions.append({"node_id": node_id, "decision": decision})
