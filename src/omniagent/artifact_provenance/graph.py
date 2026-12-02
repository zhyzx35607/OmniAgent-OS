"""Bounded graph construction, lineage, and payload integrity verification."""

from __future__ import annotations

import hashlib
import json
from collections import deque
from collections.abc import Iterable
from typing import Any

from .model import Artifact, Edge, digest_bytes, record_dict


class ArtifactGraph:
    def __init__(self, artifacts: Iterable[Artifact] = (), edges: Iterable[Edge] = (),
                 payloads: dict[str, bytes] | None = None) -> None:
        self.artifacts: dict[str, Artifact] = {}
        self.edges: dict[str, Edge] = {}
        self.payloads = dict(payloads or {})
        pending = list(artifacts)
        while pending:
            ready = [item for item in pending if all(parent in self.artifacts
                                                     for parent in item.parents)]
            if not ready:
                raise ValueError("artifact references missing parents")
            for artifact in ready:
                prior = self.artifacts.get(artifact.artifact_id)
                if prior is not None and prior != artifact:
                    raise ValueError("inconsistent artifact identifier")
                self.artifacts[artifact.artifact_id] = artifact
                pending.remove(artifact)
        for edge in edges:
            self.add_edge(edge)
        self._assert_acyclic()

    def add_artifact(self, artifact: Artifact, payload: bytes | None = None) -> None:
        if any(parent not in self.artifacts for parent in artifact.parents):
            raise ValueError("artifact references a missing parent")
        if payload is not None and artifact.payload_digest != digest_bytes(payload):
            raise ValueError("payload digest does not match artifact")
        previous = self.artifacts.get(artifact.artifact_id)
        if previous is not None and previous != artifact:
            raise ValueError("inconsistent artifact identifier")
        # Validate generated edges before mutating either map.
        generated = [Edge.create("derives_from", parent, artifact.artifact_id)
                     for parent in artifact.parents]
        if any(edge.edge_id in self.edges and self.edges[edge.edge_id] != edge
               for edge in generated):
            raise ValueError("inconsistent edge identifier")
        self.artifacts[artifact.artifact_id] = artifact
        for edge in generated:
            self.add_edge(edge)
        if payload is not None:
            self.payloads[artifact.artifact_id] = payload

    def add_edge(self, edge: Edge) -> None:
        previous = self.edges.get(edge.edge_id)
        if previous is not None and previous != edge:
            raise ValueError("inconsistent edge identifier")
        if edge.source not in self.artifacts or edge.target not in self.artifacts:
            raise ValueError(f"edge {edge.edge_id} references a missing parent or child")
        self.edges[edge.edge_id] = edge

    def _assert_acyclic(self) -> None:
        adjacency: dict[str, list[str]] = {}
        for edge in self.edges.values():
            adjacency.setdefault(edge.source, []).append(edge.target)
        active: set[str] = set()
        done: set[str] = set()

        def visit(node: str) -> None:
            if node in active:
                raise ValueError("provenance graph contains a cycle")
            if node in done:
                return
            active.add(node)
            for target in adjacency.get(node, ()):
                visit(target)
            active.remove(node)
            done.add(node)

        for node in self.artifacts:
            visit(node)

    def lineage(self, artifact_id: str, direction: str = "ancestors", *, max_depth: int = 32,
                limit: int = 1000) -> tuple[Artifact, ...]:
        if direction not in {"ancestors", "descendants"}:
            raise ValueError("direction must be ancestors or descendants")
        if isinstance(max_depth, bool) or max_depth < 0 or isinstance(limit, bool) or limit < 1:
            raise ValueError("max_depth and limit are outside their valid bounds")
        if artifact_id not in self.artifacts:
            raise KeyError(f"unknown artifact {artifact_id}")
        adjacency: dict[str, list[str]] = {}
        for edge in self.edges.values():
            left, right = ((edge.target, edge.source) if direction == "ancestors"
                           else (edge.source, edge.target))
            adjacency.setdefault(left, []).append(right)
        found: list[Artifact] = []
        seen = {artifact_id}
        queue = deque([(artifact_id, 0)])
        while queue:
            current, depth = queue.popleft()
            if depth >= max_depth:
                continue
            for neighbor in sorted(adjacency.get(current, ())):
                if neighbor in seen:
                    continue
                seen.add(neighbor)
                found.append(self.artifacts[neighbor])
                if len(found) > limit:
                    raise ValueError("lineage exceeds result limit")
                queue.append((neighbor, depth + 1))
        return tuple(found)

    def verify(self, payloads: dict[str, bytes] | None = None) -> dict[str, Any]:
        supplied = self.payloads | (payloads or {})
        altered: set[str] = set()
        missing: set[str] = set()
        missing_parents: set[str] = set()
        for identity, artifact in self.artifacts.items():
            missing_parents.update(parent for parent in artifact.parents
                                   if parent not in self.artifacts)
            declared = artifact.content.get("input_digest")
            if declared is not None and (not isinstance(declared, str)
                                         or declared != artifact.payload_digest):
                altered.add(identity)
            if artifact.payload_digest is None:
                continue
            data = supplied.get(identity)
            if data is None:
                missing.add(identity)
            elif digest_bytes(data) != artifact.payload_digest:
                altered.add(identity)
        affected = set(altered)
        for identity in tuple(altered):
            affected.update(item.artifact_id for item in self.lineage(
                identity, "descendants", max_depth=len(self.artifacts), limit=len(self.artifacts)))
        return {"valid": not altered and not missing and not missing_parents,
                "altered": sorted(altered),
                "missing_content": sorted(missing),
                "affected_descendants": sorted(affected - altered),
                "missing_parents": sorted(missing_parents)}

    def export_jsonl(self) -> str:
        records = [record_dict(item) for item in self.artifacts.values()]
        records.extend(record_dict(item) for item in self.edges.values())
        return "".join(json.dumps(record, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=False, allow_nan=False) + "\n"
                       for record in sorted(records, key=lambda item: item["artifact_id"]
                                            if item["record_type"] == "artifact"
                                            else item["edge_id"]))


class GraphBuilder:
    def __init__(self, *, max_nodes: int = 10000, max_edges: int = 50000) -> None:
        if max_nodes < 1 or max_edges < 0:
            raise ValueError("graph bounds must be positive")
        self.graph = ArtifactGraph()
        self.max_nodes, self.max_edges = max_nodes, max_edges
        self._keys: dict[tuple[str, str], str] = {}

    def add(self, kind: str, run_id: str, key: str, content: dict[str, Any] | None = None,
            *, payload: bytes | None = None, parents: Iterable[str] = ()) -> Artifact:
        digest = hashlib.sha256(payload).hexdigest() if payload is not None else None
        parent_ids = tuple(sorted(set(parents)))
        artifact = Artifact.create(kind, run_id, key, content, digest, parent_ids)
        prior_id = self._keys.get((run_id, key))
        if prior_id is not None and prior_id != artifact.artifact_id:
            raise ValueError("inconsistent identifiers for run/key")
        if (artifact.artifact_id not in self.graph.artifacts
                and len(self.graph.artifacts) >= self.max_nodes):
            raise ValueError("maximum graph node count exceeded")
        if len(self.graph.edges) + len(parent_ids) > self.max_edges:
            raise ValueError("maximum graph edge count exceeded")
        if any(parent not in self.graph.artifacts for parent in parent_ids):
            raise ValueError("artifact references a missing parent")
        existing = self.graph.artifacts.get(artifact.artifact_id)
        old_key = self._keys.get((run_id, key))
        self.graph.add_artifact(artifact, payload)
        self._keys[(run_id, key)] = artifact.artifact_id
        try:
            self.graph._assert_acyclic()
        except ValueError:
            if existing is None:
                del self.graph.artifacts[artifact.artifact_id]
                for parent in parent_ids:
                    edge = Edge.create("derives_from", parent, artifact.artifact_id)
                    self.graph.edges.pop(edge.edge_id, None)
                self.graph.payloads.pop(artifact.artifact_id, None)
            if old_key is None:
                self._keys.pop((run_id, key), None)
            else:
                self._keys[(run_id, key)] = old_key
            raise
        return artifact

    def ingest(self, event: dict[str, Any]) -> Artifact:
        if not isinstance(event, dict):
            raise ValueError("run event must be an object")
        payload = event.get("payload")
        if payload is not None and not isinstance(payload, (str, bytes)):
            raise ValueError("payload must be a string or bytes")
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        parents = event.get("parents", ())
        if not isinstance(parents, (list, tuple)):
            raise ValueError("parents must be a list of artifact identities")
        kind, run_id, key = event.get("kind"), event.get("run_id"), event.get("key")
        if not isinstance(kind, str) or not isinstance(run_id, str) or not isinstance(key, str):
            raise ValueError("kind, run_id, and key must be strings")
        content = event.get("content", {})
        if not isinstance(content, dict):
            raise ValueError("content must be an object")
        # Convenient event references preserve explicit parent lists while making
        # task/input/tool/output run records easy to express in JSONL.
        related = event.get("task")
        if related is not None:
            if kind != "task" or not isinstance(related, str):
                raise ValueError("task reference is valid only on task events and must be a key")
            parents = (*parents, self._resolve(run_id, related))
        for field in ("inputs", "tool_calls", "outputs"):
            references = event.get(field, ())
            if not isinstance(references, (list, tuple)) or any(
                not isinstance(reference, str) for reference in references
            ):
                raise ValueError(f"{field} must be a list of artifact keys")
            if kind == "task" and field in {"inputs", "tool_calls", "outputs"}:
                parents = (*parents, *(self._resolve(run_id, reference)
                                       for reference in references))
            elif references:
                raise ValueError(f"{field} references are only valid on task events")
        artifact = self.add(kind, run_id, key, content, payload=payload, parents=parents)
        return artifact

    def _resolve(self, run_id: str, key: str) -> str:
        identity = self._keys.get((run_id, key))
        if identity is None:
            raise ValueError(f"referenced artifact {key!r} is missing")
        return identity
