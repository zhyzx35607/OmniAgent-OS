"""Incremental typed graph and deterministic deadlock diagnostics."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class DependencyKind(StrEnum):
    TASK = "task"
    TOOL = "tool"
    RESOURCE = "resource"


EdgeKind = DependencyKind


@dataclass(frozen=True, order=True)
class DependencyEdge:
    source: str
    target: str
    kind: DependencyKind = DependencyKind.TASK

    def __post_init__(self) -> None:
        if not self.source or not self.target:
            raise ValueError("node identifiers must be non-empty strings")
        if not isinstance(self.kind, DependencyKind):
            object.__setattr__(self, "kind", DependencyKind(self.kind))


class DependencyGraph:
    """Bounded mutable dependency graph with SCC and canonical cycle analysis."""

    def __init__(self, max_nodes: int = 10_000, max_edges: int = 50_000) -> None:
        if (type(max_nodes) is not int or max_nodes < 1 or type(max_edges) is not int
                or max_edges < 1):
            raise ValueError("graph limits must be positive integers")
        self.max_nodes = max_nodes
        self.max_edges = max_edges
        self.nodes: set[str] = set()
        self.edges: set[DependencyEdge] = set()

    def add_edge(
        self, source: str, target: str, kind: DependencyKind = DependencyKind.TASK
    ) -> bool:
        edge = DependencyEdge(source, target, kind)
        if edge in self.edges:
            return False
        if len(self.edges) >= self.max_edges:
            raise ValueError("edge_limit_exceeded")
        new_nodes = {source, target} - self.nodes
        if len(self.nodes) + len(new_nodes) > self.max_nodes:
            raise ValueError("node_limit_exceeded")
        self.nodes.update(new_nodes)
        self.edges.add(edge)
        return True

    def remove_edge(
        self, source: str, target: str, kind: DependencyKind = DependencyKind.TASK
    ) -> bool:
        edge = DependencyEdge(source, target, kind)
        if edge not in self.edges:
            return False
        self.edges.remove(edge)
        return True

    def adjacency(self) -> dict[str, tuple[str, ...]]:
        result: dict[str, set[str]] = {node: set() for node in self.nodes}
        for edge in self.edges:
            result[edge.source].add(edge.target)
        return {node: tuple(sorted(targets)) for node, targets in result.items()}

    def strongly_connected_components(self) -> list[list[str]]:
        graph = self.adjacency()
        index = 0
        indices: dict[str, int] = {}
        low: dict[str, int] = {}
        stack: list[str] = []
        active: set[str] = set()
        components: list[list[str]] = []

        def visit(node: str) -> None:
            nonlocal index
            indices[node] = low[node] = index
            index += 1
            stack.append(node)
            active.add(node)
            for target in graph[node]:
                if target not in indices:
                    visit(target)
                    low[node] = min(low[node], low[target])
                elif target in active:
                    low[node] = min(low[node], indices[target])
            if low[node] == indices[node]:
                component: list[str] = []
                while True:
                    target = stack.pop()
                    active.remove(target)
                    component.append(target)
                    if target == node:
                        break
                components.append(sorted(component))

        for node in sorted(graph):
            if node not in indices:
                visit(node)
        return sorted(components)

    def cycle_witnesses(self) -> list[list[str]]:
        graph = self.adjacency()
        witnesses: list[list[str]] = []
        for component in self.strongly_connected_components():
            members = set(component)
            if len(component) == 1 and component[0] not in graph[component[0]]:
                continue
            start = component[0]
            path = [start]
            visited = {start}

            def seek(node: str, *, start: str = start, members: set[str] = members,
                     path: list[str] = path, visited: set[str] = visited) -> bool:
                for target in graph[node]:
                    if target not in members:
                        continue
                    if target == start:
                        path.append(start)
                        return True
                    if target not in visited:
                        visited.add(target)
                        path.append(target)
                        if seek(target):
                            return True
                        path.pop()
                        visited.remove(target)
                return False

            seek(start)
            witnesses.append(path)
        return witnesses

    def diagnostics(self) -> dict[str, Any]:
        components = self.strongly_connected_components()
        cycles = self.cycle_witnesses()
        return {"version": 1, "cyclic": bool(cycles), "components": components,
                "cycles": cycles, "action": "quarantine_or_recover" if cycles else "continue"}


def replay_lines(lines: list[str], max_nodes: int = 10_000, max_edges: int = 50_000) -> list[str]:
    graph = DependencyGraph(max_nodes, max_edges)
    output: list[str] = []
    for number, line in enumerate(lines, 1):
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("version") != 1:
                raise ValueError("unsupported_version")
            operation = event.get("op")
            if operation == "add":
                kind = DependencyKind(event.get("kind", "task"))
                graph.add_edge(event["source"], event["target"], kind)
            elif operation == "remove":
                kind = DependencyKind(event.get("kind", "task"))
                graph.remove_edge(event["source"], event["target"], kind)
            elif operation != "diagnose":
                raise ValueError("invalid_operation")
            output.append(json.dumps(graph.diagnostics(), sort_keys=True, separators=(",", ":")))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
            stable_errors = {"unsupported_version", "invalid_operation",
                             "edge_limit_exceeded", "node_limit_exceeded"}
            code = str(error) if str(error) in stable_errors else "invalid_event"
            output.append(json.dumps(
                {"version": 1, "error": code, "line": number},
                sort_keys=True, separators=(",", ":")
            ))
    return output
