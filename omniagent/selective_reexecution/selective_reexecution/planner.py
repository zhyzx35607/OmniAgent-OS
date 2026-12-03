"""Dependency-aware invalidation and deterministic reexecution planning."""

from __future__ import annotations

import heapq
import re
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .manifest import StepManifest, digest_json

_DIGEST = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class ReexecutionPlan:
    order: tuple[str, ...]
    execute: tuple[str, ...]
    reuse: tuple[str, ...]
    invalidated: tuple[str, ...]
    frontier: tuple[str, ...]
    blocked: tuple[str, ...]
    diagnostics: tuple[dict[str, Any], ...]
    reasons: Mapping[str, tuple[str, ...]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "order": list(self.order),
            "execute": list(self.execute),
            "reuse": list(self.reuse),
            "invalidated": list(self.invalidated),
            "frontier": list(self.frontier),
            "blocked": list(self.blocked),
            "diagnostics": list(self.diagnostics),
            "reasons": {step: list(items) for step, items in sorted(self.reasons.items())},
        }


def _normalize(manifests: Iterable[StepManifest | Mapping[str, Any]]) -> list[StepManifest]:
    result = [item if isinstance(item, StepManifest) else StepManifest.from_dict(item)
              for item in manifests]
    if len({item.step_id for item in result}) != len(result):
        raise ValueError("step_id values must be unique")
    producers: dict[str, str] = {}
    for manifest in result:
        for artifact in manifest.outputs:
            if artifact in producers:
                raise ValueError(
                    f"artifact {artifact!r} is produced by both {producers[artifact]!r} "
                    f"and {manifest.step_id!r}"
                )
            producers[artifact] = manifest.step_id
    return result


def _override_digest(value: Any) -> str:
    if isinstance(value, str) and _DIGEST.fullmatch(value):
        return value
    return digest_json(value)


def _topological_order(
    manifests: Sequence[StepManifest], dependencies: Mapping[str, set[str]]
) -> tuple[list[str], list[str]]:
    consumers: dict[str, list[str]] = defaultdict(list)
    indegree = {item.step_id: len(dependencies[item.step_id]) for item in manifests}
    for step_id, parents in dependencies.items():
        for parent in parents:
            consumers[parent].append(step_id)
    ready = [step for step, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        step = heapq.heappop(ready)
        order.append(step)
        for consumer in sorted(consumers[step]):
            indegree[consumer] -= 1
            if indegree[consumer] == 0:
                heapq.heappush(ready, consumer)
    return order, sorted(step for step, degree in indegree.items() if degree)


def _cycle_path(dependencies: Mapping[str, set[str]], remaining: set[str]) -> list[str]:
    """Return one deterministic directed cycle from the Kahn residual graph."""
    state: dict[str, int] = {}
    parent: dict[str, str] = {}
    for start in sorted(remaining):
        if state.get(start, 0):
            continue
        state[start] = 1
        stack: list[tuple[str, Any]] = [
            (start, iter(sorted(dependencies[start] & remaining)))
        ]
        while stack:
            node, neighbors = stack[-1]
            neighbor = next(neighbors, None)
            if neighbor is None:
                state[node] = 2
                stack.pop()
            elif state.get(neighbor, 0) == 0:
                parent[neighbor] = node
                state[neighbor] = 1
                stack.append((neighbor, iter(sorted(dependencies[neighbor] & remaining))))
            elif state[neighbor] == 1:
                path = [node]
                while path[-1] != neighbor:
                    path.append(parent[path[-1]])
                path.reverse()
                path.append(neighbor)
                return path
    return sorted(remaining)


def plan_reexecution(
    manifests: Iterable[StepManifest | Mapping[str, Any]],
    *,
    current_inputs: Mapping[str, Any] | None = None,
    tool_versions: Mapping[str, str] | None = None,
    policy_fingerprints: Mapping[str, str] | None = None,
    available_artifacts: Mapping[str, str] | None = None,
    safe_replay_contracts: Iterable[str] = (),
) -> ReexecutionPlan:
    """Return a verified reuse set and deterministic topological execution plan.

    ``available_artifacts=None`` trusts the completed trace's recorded output digests.
    Passing a mapping checks every expected output and declared external read against
    that artifact inventory, including missing keys.
    """
    steps = _normalize(manifests)
    for name, value in (
        ("current_inputs", current_inputs),
        ("tool_versions", tool_versions),
        ("policy_fingerprints", policy_fingerprints),
    ):
        if value is not None and not isinstance(value, Mapping):
            raise ValueError(f"{name} must be an object")
    if available_artifacts is not None:
        if not isinstance(available_artifacts, Mapping):
            raise ValueError("available_artifacts must be an object")
        for key, digest in available_artifacts.items():
            if not isinstance(key, str) or not key.strip() or not isinstance(digest, str) \
                    or not _DIGEST.fullmatch(digest):
                raise ValueError("available_artifacts must map non-empty keys to SHA-256 digests")
    current_inputs = current_inputs or {}
    tool_versions = tool_versions or {}
    policy_fingerprints = policy_fingerprints or {}
    safe_contracts = set(safe_replay_contracts)
    available = None if available_artifacts is None else dict(available_artifacts)

    by_id = {step.step_id: step for step in steps}
    producer = {key: step.step_id for step in steps for key in step.outputs}
    dependencies = {step.step_id: set() for step in steps}
    consumers: dict[str, set[str]] = defaultdict(set)
    reasons: dict[str, set[str]] = defaultdict(set)
    diagnostics: list[dict[str, Any]] = []
    missing_reads: set[str] = set()
    input_order = [step.step_id for step in steps]

    for index, step in enumerate(steps):
        if not step.reads_declared:
            dependencies[step.step_id].update(input_order[:index])
            reasons[step.step_id].add("undeclared_reads")
            diagnostics.append({
                "code": "undeclared_reads",
                "step_id": step.step_id,
                "detail": "the step is conservatively invalidated and depends on prior trace steps",
            })
        for artifact, expected_digest in step.reads.items():
            parent = producer.get(artifact)
            if parent is not None:
                dependencies[step.step_id].add(parent)
                if by_id[parent].outputs[artifact] != expected_digest:
                    reasons[step.step_id].add(f"read_digest_mismatch:{artifact}")
                    diagnostics.append({
                        "code": "read_digest_mismatch",
                        "step_id": step.step_id,
                        "artifact": artifact,
                        "producer": parent,
                    })
            elif available is not None:
                actual_digest = available.get(artifact)
                if actual_digest is None:
                    reasons[step.step_id].add(f"missing_read_artifact:{artifact}")
                    missing_reads.add(step.step_id)
                    diagnostics.append({
                        "code": "missing_artifact",
                        "step_id": step.step_id,
                        "artifact": artifact,
                        "role": "read",
                    })
                elif actual_digest != expected_digest:
                    reasons[step.step_id].add(f"read_digest_mismatch:{artifact}")
                    diagnostics.append({
                        "code": "read_digest_mismatch",
                        "step_id": step.step_id,
                        "artifact": artifact,
                        "expected": expected_digest,
                        "actual": actual_digest,
                    })

    for child, parents in dependencies.items():
        for parent in parents:
            consumers[parent].add(child)

    order, cyclic = _topological_order(steps, dependencies)
    if cyclic:
        cycle_path = _cycle_path(dependencies, set(cyclic))
        diagnostics.append({
            "code": "dependency_cycle",
            "cycle": cycle_path,
            "blocked_steps": cyclic,
            "detail": "no topological reexecution plan exists for the reported dependency graph",
        })
        return ReexecutionPlan(
            order=(), execute=(), reuse=(), invalidated=tuple(sorted(by_id)),
            frontier=tuple(cycle_path[:-1]),
            blocked=tuple(sorted(by_id)), diagnostics=tuple(diagnostics),
            reasons={step: ("dependency_cycle",) for step in sorted(by_id)},
        )

    frontier: set[str] = set()
    for step in steps:
        if step.step_id in current_inputs:
            if _override_digest(current_inputs[step.step_id]) != step.input_digest:
                reasons[step.step_id].add("input_changed")
        version = tool_versions.get(step.tool_name)
        if version is not None and version != step.tool_version:
            reasons[step.step_id].add("tool_version_changed")
        policy = policy_fingerprints.get(
            step.step_id, policy_fingerprints.get(step.policy_fingerprint)
        )
        if policy is not None and policy != step.policy_fingerprint:
            reasons[step.step_id].add("policy_fingerprint_changed")
        for artifact, expected_digest in step.outputs.items():
            if available is None:
                continue
            actual_digest = available.get(artifact)
            if actual_digest is None:
                reasons[step.step_id].add(f"missing_output_artifact:{artifact}")
                diagnostics.append({
                    "code": "missing_artifact",
                    "step_id": step.step_id,
                    "artifact": artifact,
                    "role": "output",
                })
            elif actual_digest != expected_digest:
                reasons[step.step_id].add(f"output_digest_mismatch:{artifact}")
                diagnostics.append({
                    "code": "output_digest_mismatch",
                    "step_id": step.step_id,
                    "artifact": artifact,
                    "expected": expected_digest,
                    "actual": actual_digest,
                })
        if reasons[step.step_id]:
            frontier.add(step.step_id)

    invalidated = set(frontier)
    queue = deque(sorted(frontier))
    while queue:
        parent = queue.popleft()
        for child in sorted(consumers[parent]):
            if child not in invalidated:
                invalidated.add(child)
                reasons[child].add(f"dependency_invalidated:{parent}")
                queue.append(child)
            elif f"dependency_invalidated:{parent}" not in reasons[child] and parent in invalidated:
                reasons[child].add(f"dependency_invalidated:{parent}")

    execute = []
    reuse = []
    blocked = []
    for step_id in order:
        step = by_id[step_id]
        safe = step.determinism == "deterministic" or (
            step.replay_contract is not None and step.replay_contract in safe_contracts
        )
        blocked_parent = next(
            (parent for parent in sorted(dependencies[step_id]) if parent in blocked), None
        )
        if step_id in missing_reads:
            blocked.append(step_id)
            reasons[step_id].add("missing_read_artifact_unavailable")
        elif blocked_parent is not None:
            blocked.append(step_id)
            reasons[step_id].add(f"blocked_dependency:{blocked_parent}")
            diagnostics.append({
                "code": "blocked_dependency",
                "step_id": step_id,
                "dependency": blocked_parent,
            })
        elif step_id in invalidated:
            if safe:
                execute.append(step_id)
            else:
                blocked.append(step_id)
                reasons[step_id].add("unsafe_replay_requires_contract")
                diagnostics.append({
                    "code": "unsafe_replay_requires_contract",
                    "step_id": step_id,
                    "determinism": step.determinism,
                    "replay_contract": step.replay_contract,
                })
        elif safe:
            reuse.append(step_id)
        else:
            blocked.append(step_id)
            reasons[step_id].add("unsafe_cache_reuse_requires_contract")
            diagnostics.append({
                "code": "unsafe_cache_reuse_requires_contract",
                "step_id": step_id,
                "determinism": step.determinism,
                "replay_contract": step.replay_contract,
            })

    return ReexecutionPlan(
        order=tuple(order),
        execute=tuple(execute),
        reuse=tuple(reuse),
        invalidated=tuple(step for step in order if step in invalidated),
        frontier=tuple(step for step in order if step in frontier),
        blocked=tuple(blocked),
        diagnostics=tuple(diagnostics),
        reasons={step: tuple(sorted(items)) for step, items in sorted(reasons.items()) if items},
    )
