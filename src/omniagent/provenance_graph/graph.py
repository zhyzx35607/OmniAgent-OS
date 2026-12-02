"""Deterministic append-only storage and bounded lineage queries."""

from __future__ import annotations

import json
import threading
from collections import deque
from collections.abc import Iterable
from pathlib import Path

from .model import Edge, Node, Record, record_from_dict, record_to_dict


class IdentityConflict(ValueError):
    """An identity was reused for different record contents."""


class ProvenanceGraph:
    def __init__(self, records: Iterable[Record] = ()) -> None:
        self._nodes: dict[str, Node] = {}
        self._edges: dict[str, Edge] = {}
        self._lock = threading.RLock()
        self.merge(records)

    def append(self, record: Record) -> bool:
        if not isinstance(record, Node | Edge):
            raise TypeError("record must be a Node or Edge")
        with self._lock:
            table = self._nodes if isinstance(record, Node) else self._edges
            existing = table.get(record.node_id if isinstance(record, Node) else record.edge_id)
            identity = record.node_id if isinstance(record, Node) else record.edge_id
            if existing is not None:
                if existing != record:
                    raise IdentityConflict(
                        f"conflicting {type(record).__name__.lower()} identity {identity}"
                    )
                return False
            if isinstance(record, Edge):
                source, target = self._nodes.get(record.source), self._nodes.get(record.target)
                if source is None or target is None:
                    raise ValueError(f"edge {identity} references a missing node")
                self._validate_edge_runs(record, source, target)
            table[identity] = record
            return True

    def merge(self, records: Iterable[Record]) -> int:
        """Merge atomically; duplicates are idempotent and conflicting IDs fail."""
        incoming = list(records)
        if any(not isinstance(record, Node | Edge) for record in incoming):
            raise TypeError("records must contain only Node or Edge values")
        with self._lock:
            nodes = dict(self._nodes)
            edges = dict(self._edges)
            for record in incoming:
                table = nodes if isinstance(record, Node) else edges
                identity = record.node_id if isinstance(record, Node) else record.edge_id
                previous = table.get(identity)
                if previous is not None and previous != record:
                    raise IdentityConflict(
                        f"conflicting {type(record).__name__.lower()} identity {identity}"
                    )
                table[identity] = record
            for edge in edges.values():
                if edge.source not in nodes or edge.target not in nodes:
                    raise ValueError(f"edge {edge.edge_id} references a missing node")
                self._validate_edge_runs(edge, nodes[edge.source], nodes[edge.target])
            self._nodes, self._edges = nodes, edges
            return len(incoming)

    @staticmethod
    def _validate_edge_runs(edge: Edge, source: Node, target: Node) -> None:
        # The edge is correlated to the operation that created the relation. A
        # consumed artifact may belong to another run, while produced/tool nodes
        # must be owned by the edge's run.
        if edge.edge_type == "contains":
            if source.node_type != "run" or source.run_id != edge.run_id:
                raise ValueError(f"contains edge {edge.edge_id} must originate at its run node")
            if target.run_id != edge.run_id:
                raise ValueError(f"contains edge {edge.edge_id} target belongs to another run")
        elif edge.edge_type in {"produces", "informs"}:
            if source.run_id != edge.run_id or target.run_id != edge.run_id:
                raise ValueError(f"{edge.edge_type} edge {edge.edge_id} crosses run ownership")

    def nodes(self) -> tuple[Node, ...]:
        return tuple(self._nodes[key] for key in sorted(self._nodes))

    def edges(self) -> tuple[Edge, ...]:
        return tuple(self._edges[key] for key in sorted(self._edges))

    def records(self) -> tuple[Record, ...]:
        return (*self.nodes(), *self.edges())

    def lineage(
        self, node_id: str, direction: str = "ancestors", *, max_depth: int = 32, limit: int = 1000
    ) -> tuple[Node, ...]:
        if direction not in {"ancestors", "descendants"}:
            raise ValueError("direction must be ancestors or descendants")
        if not isinstance(max_depth, int) or isinstance(max_depth, bool) or max_depth < 0:
            raise ValueError("max_depth must be a non-negative integer")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be a positive integer")
        if node_id not in self._nodes:
            raise KeyError(f"unknown node {node_id}")
        adjacency: dict[str, list[str]] = {}
        for edge in sorted(self._edges.values(), key=lambda item: item.edge_id):
            a, b = (
                (edge.target, edge.source)
                if direction == "ancestors"
                else (edge.source, edge.target)
            )
            adjacency.setdefault(a, []).append(b)
        found: list[Node] = []
        seen = {node_id}
        queue = deque([(node_id, 0)])
        while queue:
            current, depth = queue.popleft()
            if depth >= max_depth:
                continue
            for neighbor in sorted(adjacency.get(current, ())):
                if neighbor in seen:
                    continue
                seen.add(neighbor)
                found.append(self._nodes[neighbor])
                if len(found) > limit:
                    raise ValueError(f"lineage exceeds result limit {limit}")
                queue.append((neighbor, depth + 1))
        return tuple(found)

    def shortest_lineage(
        self, source_id: str, target_id: str, *, max_depth: int = 32
    ) -> tuple[Node, ...]:
        if source_id not in self._nodes or target_id not in self._nodes:
            raise KeyError("unknown source or target node")
        if not isinstance(max_depth, int) or isinstance(max_depth, bool) or max_depth < 0:
            raise ValueError("max_depth must be a non-negative integer")
        adjacency: dict[str, list[str]] = {}
        for edge in sorted(self._edges.values(), key=lambda item: item.edge_id):
            adjacency.setdefault(edge.source, []).append(edge.target)
        queue = deque([(source_id, (source_id,))])
        seen = {source_id}
        while queue:
            current, path = queue.popleft()
            if current == target_id:
                return tuple(self._nodes[item] for item in path)
            if len(path) - 1 >= max_depth:
                continue
            for neighbor in sorted(adjacency.get(current, ())):
                if neighbor not in seen:
                    seen.add(neighbor)
                    queue.append((neighbor, (*path, neighbor)))
        return ()

    @classmethod
    def from_jsonl(cls, data: str | bytes) -> ProvenanceGraph:
        if isinstance(data, bytes):
            data = data.decode("utf-8")
        records: list[Record] = []
        for number, line in enumerate(data.splitlines(), 1):
            if not line.strip():
                raise ValueError(f"line {number}: blank lines are invalid")
            try:
                records.append(
                    record_from_dict(
                        json.loads(
                            line,
                            parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)),
                        )
                    )
                )
            except (json.JSONDecodeError, ValueError) as error:
                raise ValueError(f"line {number}: {error}") from error
        return cls(records)

    def export_jsonl(self) -> str:
        return "".join(
            json.dumps(
                record_to_dict(record),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            + "\n"
            for record in self.records()
        )

    def append_jsonl(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(self.export_jsonl())
