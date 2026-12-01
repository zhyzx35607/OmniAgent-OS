"""Versioned task-graph definitions and deterministic validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

GRAPH_VERSION = 1


@dataclass(frozen=True)
class TaskNode:
    node_id: str
    depends_on: tuple[str, ...] = ()
    payload: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> TaskNode:
        if not isinstance(value, dict):
            raise ValueError("each graph node must be an object")
        node_id = value.get("id")
        dependencies = value.get("depends_on", [])
        payload = value.get("payload", {})
        if not isinstance(node_id, str) or not node_id:
            raise ValueError("node id must be a non-empty string")
        if (not isinstance(dependencies, list) or
                not all(isinstance(dependency, str) and dependency for dependency in dependencies)):
            raise ValueError(f"node {node_id}: depends_on must be a list of non-empty strings")
        if len(set(dependencies)) != len(dependencies):
            raise ValueError(f"node {node_id}: duplicate dependencies")
        if not isinstance(payload, dict):
            raise ValueError(f"node {node_id}: payload must be an object")
        return cls(node_id, tuple(dependencies), dict(payload))

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.node_id, "depends_on": list(self.depends_on),
                "payload": self.payload}


@dataclass(frozen=True)
class TaskGraph:
    graph_id: str
    nodes: tuple[TaskNode, ...]
    schema_version: int = GRAPH_VERSION

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> TaskGraph:
        if not isinstance(value, dict):
            raise ValueError("graph document must be an object")
        if value.get("schema_version") != GRAPH_VERSION:
            raise ValueError(f"graph schema_version must be {GRAPH_VERSION}")
        graph_id = value.get("id")
        nodes = value.get("nodes")
        if not isinstance(graph_id, str) or not graph_id:
            raise ValueError("graph id must be a non-empty string")
        if not isinstance(nodes, list):
            raise ValueError("graph nodes must be a list")
        graph = cls(graph_id, tuple(TaskNode.from_dict(node) for node in nodes))
        graph.validate()
        return graph

    def validate(self) -> None:
        identifiers = [node.node_id for node in self.nodes]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("duplicate node id")
        known = set(identifiers)
        missing = sorted((node.node_id, dependency) for node in self.nodes
                         for dependency in node.depends_on if dependency not in known)
        if missing:
            details = ", ".join(f"{node} -> {dependency}" for node, dependency in missing)
            raise ValueError(f"missing dependencies: {details}")
        self.topological_order()

    def topological_order(self) -> tuple[str, ...]:
        dependencies = {node.node_id: set(node.depends_on) for node in self.nodes}
        dependents = {node_id: set() for node_id in dependencies}
        for node_id, required in dependencies.items():
            for dependency in required:
                if dependency in dependents:
                    dependents[dependency].add(node_id)
        ready = sorted(node_id for node_id, required in dependencies.items() if not required)
        order = []
        while ready:
            node_id = ready.pop(0)
            order.append(node_id)
            for dependent in sorted(dependents[node_id]):
                dependencies[dependent].remove(node_id)
                if not dependencies[dependent]:
                    ready.append(dependent)
                    ready.sort()
        if len(order) != len(dependencies):
            cyclic = sorted(node_id for node_id, required in dependencies.items() if required)
            raise ValueError(f"dependency cycle detected involving: {', '.join(cyclic)}")
        return tuple(order)

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": self.schema_version, "id": self.graph_id,
                "nodes": [node.to_dict() for node in self.nodes]}
