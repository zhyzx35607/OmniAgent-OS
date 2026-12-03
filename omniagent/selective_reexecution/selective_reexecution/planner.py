"""Artifact-dependency invalidation and deterministic execution ordering."""

from __future__ import annotations

import heapq
from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from typing import Any

from .model import Plan, StepManifest, _digest


def plan_reexecution(
    manifests: Sequence[StepManifest | Mapping[str, Any]],
    *,
    external_artifacts: Mapping[str, str] | None = None,
    available_artifacts: Mapping[str, str] | None = None,
    input_digests: Mapping[str, str] | None = None,
    tool_identities: Mapping[str, str] | None = None,
    policy_fingerprints: Mapping[str, str] | None = None,
) -> Plan:
    """Plan the smallest safe reexecution set and explain every invalidation.

    ``input_digests``, ``tool_identities``, and ``policy_fingerprints`` contain proposed current
    values keyed by step ID. ``available_artifacts`` can provide a verified artifact inventory;
    when omitted, the completed trace's declared outputs and external inputs form that inventory.
    A null read set means the step did not declare its reads, so any detected change invalidates
    the whole workflow conservatively.
    """
    steps = [StepManifest.from_dict(item) for item in manifests]
    by_id: dict[str, StepManifest] = {}
    diagnostics: list[dict[str, Any]] = []
    for step in steps:
        if step.step_id in by_id:
            diagnostics.append({"code": "duplicate_step", "step_id": step.step_id})
        by_id[step.step_id] = step
    ids = sorted(by_id)

    external = _digest_map("external_artifacts", external_artifacts or {})
    declared_outputs: dict[str, str] = {}
    producers: dict[str, str] = {}
    for step_id in ids:
        for artifact_id, digest in by_id[step_id].output_artifacts.items():
            if artifact_id in producers:
                diagnostics.append({"code": "duplicate_artifact", "artifact_id": artifact_id,
                                    "steps": sorted((producers[artifact_id], step_id))})
                continue
            producers[artifact_id] = step_id
            declared_outputs[artifact_id] = digest

    if available_artifacts is None:
        inventory = {**external, **declared_outputs}
    else:
        inventory = _digest_map("available_artifacts", available_artifacts)

    children: dict[str, set[str]] = defaultdict(set)
    parents: dict[str, set[str]] = defaultdict(set)
    direct: dict[str, set[str]] = defaultdict(set)

    # An explicit inventory lets callers distinguish a trace record from an artifact that still
    # exists and matches its recorded content digest.
    for artifact_id, producer in producers.items():
        if artifact_id not in inventory:
            direct[producer].add(f"missing_output_artifact:{artifact_id}")
            diagnostics.append({"code": "missing_artifact", "artifact_id": artifact_id,
                                "step_id": producer, "kind": "output"})
        elif inventory[artifact_id] != declared_outputs[artifact_id]:
            direct[producer].add(f"output_digest_mismatch:{artifact_id}")
            diagnostics.append({"code": "artifact_digest_mismatch", "artifact_id": artifact_id,
                                "step_id": producer, "expected": declared_outputs[artifact_id],
                                "available": inventory[artifact_id]})

    for artifact_id, digest in external.items():
        if artifact_id in inventory and inventory[artifact_id] != digest:
            diagnostics.append({"code": "external_digest_mismatch", "artifact_id": artifact_id,
                                "expected": digest, "available": inventory[artifact_id]})

    for step_id in ids:
        reads = by_id[step_id].read_set
        if reads is None:
            continue
        for artifact_id, digest in reads.items():
            producer = producers.get(artifact_id)
            if producer is not None:
                parents[step_id].add(producer)
                children[producer].add(step_id)
                expected = declared_outputs[artifact_id]
                if digest != expected:
                    direct[step_id].add(f"read_digest_mismatch:{artifact_id}")
                    diagnostics.append({"code": "read_digest_mismatch", "step_id": step_id,
                                        "artifact_id": artifact_id, "recorded": digest,
                                        "producer_digest": expected})
            elif artifact_id not in external:
                direct[step_id].add(f"missing_read_artifact:{artifact_id}")
                diagnostics.append({"code": "missing_artifact", "artifact_id": artifact_id,
                                    "step_id": step_id, "kind": "read"})
            elif artifact_id not in inventory:
                direct[step_id].add(f"missing_read_artifact:{artifact_id}")
                diagnostics.append({"code": "missing_artifact", "artifact_id": artifact_id,
                                    "step_id": step_id, "kind": "read"})
            elif external[artifact_id] != digest or inventory[artifact_id] != digest:
                direct[step_id].add(f"read_digest_mismatch:{artifact_id}")
                diagnostics.append({"code": "read_digest_mismatch", "step_id": step_id,
                                    "artifact_id": artifact_id, "recorded": digest,
                                    "external_digest": external[artifact_id],
                                    "available_digest": inventory[artifact_id]})

    _record_changes("input_digest_changed", by_id, input_digests, direct)
    _record_changes("tool_identity_changed", by_id, tool_identities, direct)
    _record_changes("policy_fingerprint_changed", by_id, policy_fingerprints, direct)

    # If any read contract is absent, declared edges cannot prove independence. In that case,
    # retaining any cached step after an observed change would be unsound.
    if any(step.read_set is None for step in by_id.values()) and direct:
        for step_id, step in by_id.items():
            if step.read_set is None:
                direct[step_id].add("undeclared_reads_conservative_invalidation")
            else:
                direct[step_id].add("workflow_has_undeclared_reads")

    order, cyclic = _topological_order(ids, parents, children)
    if cyclic:
        cycle_nodes = _cycle_nodes(cyclic, children, parents)
        diagnostics.append({
            "code": "dependency_cycle",
            "step_ids": sorted(cycle_nodes),
            "blocked_steps": sorted(cyclic - cycle_nodes),
            "message": "dependency cycle prevents a complete execution order",
        })

    reasons = {step_id: set(values) for step_id, values in direct.items() if values}
    queue = deque(sorted(reasons))
    visited_edges: set[tuple[str, str]] = set()
    while queue:
        parent_id = queue.popleft()
        for child_id in sorted(children[parent_id]):
            edge = parent_id, child_id
            if edge in visited_edges:
                continue
            visited_edges.add(edge)
            cause = f"dependency_changed:{parent_id}"
            if cause not in reasons.setdefault(child_id, set()):
                reasons[child_id].add(cause)
                queue.append(child_id)

    invalidated = set(reasons)
    frontier = [
        step_id for step_id in sorted(invalidated)
        if not (parents[step_id] & invalidated)
    ]
    # The topological prefix omits cycle members; append them in stable ID order for explanation
    # only. A consumer must refuse execution while the cycle diagnostic remains.
    complete_order = order + sorted(set(ids) - set(order))
    reusable = {
        step_id for step_id, step in by_id.items()
        if step_id not in invalidated and _cache_reusable(step)
    }
    reexecute = [step_id for step_id in complete_order if step_id not in reusable]

    return Plan(
        topological_order=tuple(order),
        direct_changes={
            key: tuple(sorted(value)) for key, value in sorted(direct.items()) if value
        },
        invalidation_reasons={key: tuple(sorted(value)) for key, value in sorted(reasons.items())},
        invalidation_frontier=tuple(frontier),
        invalidated_steps=tuple(step_id for step_id in complete_order if step_id in invalidated),
        reexecute_steps=tuple(reexecute),
        reusable_steps=tuple(step_id for step_id in complete_order if step_id in reusable),
        diagnostics=tuple(sorted(diagnostics, key=lambda item: (
            item["code"], item.get("step_id", ""), item.get("artifact_id", ""),
            tuple(item.get("step_ids", ()))
        ))),
    )


def _cache_reusable(step: StepManifest) -> bool:
    return step.determinism == "deterministic" or step.replay_contract is not None


def _digest_map(name: str, values: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(values, Mapping):
        raise ValueError(f"{name} must be an object")
    result: dict[str, str] = {}
    for artifact_id, digest in values.items():
        if not isinstance(artifact_id, str) or not artifact_id.strip():
            raise ValueError(f"{name} artifact IDs must be non-empty strings")
        _digest(f"{name}[{artifact_id!r}]", digest)
        result[artifact_id] = digest
    return result


def _record_changes(
    reason: str,
    steps: Mapping[str, StepManifest],
    overrides: Mapping[str, str] | None,
    direct: dict[str, set[str]],
) -> None:
    if overrides is None:
        return
    if not isinstance(overrides, Mapping):
        raise ValueError(f"{reason} overrides must be an object")
    for step_id, value in overrides.items():
        if step_id not in steps:
            raise ValueError(f"change references unknown step {step_id!r}")
        if reason != "tool_identity_changed":
            _digest(f"{reason}[{step_id!r}]", value)
        elif not isinstance(value, str) or not value.strip():
            raise ValueError(f"tool identity for {step_id!r} must be a non-empty string")
        previous = getattr(steps[step_id], {
            "input_digest_changed": "input_digest",
            "tool_identity_changed": "tool_identity",
            "policy_fingerprint_changed": "policy_fingerprint",
        }[reason])
        if value != previous:
            direct[step_id].add(reason)


def _topological_order(
    ids: list[str], parents: Mapping[str, set[str]], children: Mapping[str, set[str]]
) -> tuple[list[str], set[str]]:
    indegree = {step_id: len(parents[step_id]) for step_id in ids}
    ready = [step_id for step_id, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        step_id = heapq.heappop(ready)
        order.append(step_id)
        for child_id in sorted(children[step_id]):
            indegree[child_id] -= 1
            if indegree[child_id] == 0:
                heapq.heappush(ready, child_id)
    return order, set(ids) - set(order)


def _cycle_nodes(
    remaining: set[str], children: Mapping[str, set[str]], parents: Mapping[str, set[str]]
) -> set[str]:
    """Find nodes in cyclic components among Kahn's remaining nodes, without recursion."""
    visited: set[str] = set()
    finished: list[str] = []
    for root in sorted(remaining):
        if root in visited:
            continue
        visited.add(root)
        stack: list[tuple[str, Any]] = [(root, iter(sorted(children[root] & remaining)))]
        while stack:
            step_id, neighbors = stack[-1]
            try:
                child_id = next(neighbors)
            except StopIteration:
                finished.append(step_id)
                stack.pop()
                continue
            if child_id not in visited:
                visited.add(child_id)
                stack.append((child_id, iter(sorted(children[child_id] & remaining))))

    assigned: set[str] = set()
    cycles: set[str] = set()
    for root in reversed(finished):
        if root in assigned:
            continue
        component: set[str] = set()
        stack = [root]
        assigned.add(root)
        while stack:
            step_id = stack.pop()
            component.add(step_id)
            for parent_id in parents[step_id] & remaining:
                if parent_id not in assigned:
                    assigned.add(parent_id)
                    stack.append(parent_id)
        if len(component) > 1 or root in children[root]:
            cycles.update(component)
    return cycles
