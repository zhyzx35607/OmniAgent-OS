"""Bounded semantic alignment and regression attribution for agent runs."""

from __future__ import annotations

from typing import Any

from .alignment import AlignmentOp, align_actions
from .model import Comparison, Difference, IdentityRules, NormalizedAction, normalize

_DEFAULT_RULES = IdentityRules()


def _record_fields(action: NormalizedAction) -> dict[str, Any]:
    fields = dict(action.raw)
    for nested_field in ("payload", "attributes"):
        nested = action.raw.get(nested_field)
        if isinstance(nested, dict):
            fields.update(nested)
    return fields


def _event(action: NormalizedAction) -> dict[str, Any]:
    fields = _record_fields(action)
    event_id = next(
        (
            str(fields[field])
            for field in (
                "event_id",
                "span_id",
                "causal_id",
                "action_id",
                "call_id",
                "tool_call_id",
            )
            if fields.get(field) is not None
        ),
        None,
    )
    return {
        "index": action.index,
        "event_id": event_id,
        "kind": action.kind,
        "agent": action.agent,
        "step": action.step,
        "tool": action.tool,
        "outcome": action.outcome,
        "elapsed": action.elapsed,
        "timestamp_offset": action.timestamp_offset,
        "inputs": action.inputs,
        "resources": action.resources,
        "dependencies": list(action.dependencies),
    }


def _references(action: NormalizedAction) -> set[str]:
    fields = _record_fields(action)
    references = {action.step} if action.step else set()
    for field in (
        "event_id",
        "span_id",
        "causal_id",
        "parent_id",
        "parent_span_id",
        "action_id",
        "call_id",
        "tool_call_id",
        "step_id",
        "step",
        "task_step",
    ):
        value = fields.get(field)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            references.add(str(value))
    return references


def _causal_descendants(
    actions: list[NormalizedAction],
    candidate_cause_index: int | None,
    baseline_cause: NormalizedAction | None,
    candidate_start: int,
) -> tuple[tuple[int, ...], str]:
    """Resolve explicit causal references, falling back to trace order when absent."""
    if candidate_start >= len(actions):
        return (), "none"
    cause = (
        actions[candidate_cause_index]
        if candidate_cause_index is not None
        and 0 <= candidate_cause_index < len(actions)
        else None
    )
    affected_references = _references(cause) if cause is not None else set()
    if baseline_cause is not None:
        affected_references.update(_references(baseline_cause))
    affected: list[int] = []
    cursor = candidate_start
    while cursor < len(actions):
        action = actions[cursor]
        if set(action.dependencies).intersection(affected_references):
            affected.append(cursor)
            affected_references.update(_references(action))
        cursor += 1
    if affected:
        return tuple(affected), "explicit_dependencies"
    if any(action.dependencies for action in actions[candidate_start:]):
        return (), "no_resolved_descendants"
    return tuple(range(candidate_start, len(actions))), "trace_order"


def _downstream_start(
    operations: list[AlignmentOp], primary: AlignmentOp, candidate_size: int
) -> int:
    if primary.candidate_index is not None:
        return primary.candidate_index + 1
    for position, operation in enumerate(operations):
        if operation is primary:
            for later in operations[position + 1 :]:
                if later.candidate_index is not None:
                    return later.candidate_index
            break
    return candidate_size


def _difference(
    operation: AlignmentOp,
    baseline: list[NormalizedAction],
    candidate: list[NormalizedAction],
) -> Difference:
    before = (
        baseline[operation.baseline_index]
        if operation.baseline_index is not None
        else None
    )
    after = (
        candidate[operation.candidate_index]
        if operation.candidate_index is not None
        else None
    )
    return Difference(
        classification=operation.classification,
        baseline_index=operation.baseline_index,
        candidate_index=operation.candidate_index,
        baseline=_event(before) if before is not None else None,
        candidate=_event(after) if after is not None else None,
        severity=operation.cost,
    )


def _compare_relative_timing(
    operations: list[AlignmentOp],
    baseline: list[NormalizedAction],
    candidate: list[NormalizedAction],
) -> list[AlignmentOp]:
    """Compare timestamps relative to the first aligned timestamp pair."""
    anchor: tuple[int, int] | None = None
    for operation in operations:
        if operation.baseline_index is None or operation.candidate_index is None:
            continue
        baseline_timestamp = baseline[operation.baseline_index].timestamp_ns
        candidate_timestamp = candidate[operation.candidate_index].timestamp_ns
        if baseline_timestamp is not None and candidate_timestamp is not None:
            anchor = baseline_timestamp, candidate_timestamp
            break

    timed_operations: list[AlignmentOp] = []
    for operation in operations:
        if operation.baseline_index is None or operation.candidate_index is None:
            timed_operations.append(operation)
            continue

        before = baseline[operation.baseline_index]
        after = candidate[operation.candidate_index]
        changed = (before.timestamp_ns is None) != (after.timestamp_ns is None)
        if (
            anchor is not None
            and before.timestamp_ns is not None
            and after.timestamp_ns is not None
        ):
            changed = (
                before.timestamp_ns - anchor[0] != after.timestamp_ns - anchor[1]
            )
        if changed and operation.classification != "substitution":
            timed_operations.append(
                AlignmentOp(
                    "substitution",
                    operation.baseline_index,
                    operation.candidate_index,
                    1.0,
                )
            )
        else:
            timed_operations.append(operation)
    return timed_operations


def compare_records(
    baseline: list[dict[str, Any]],
    candidate: list[dict[str, Any]],
    *,
    rules: IdentityRules = _DEFAULT_RULES,
    max_cells: int = 2_000_000,
    reorder_window: int = 8,
) -> Comparison:
    """Compare normalized behavior and attribute regressions to the first edit."""
    left, right = normalize(baseline, rules), normalize(candidate, rules)
    operations = align_actions(
        left,
        right,
        max_cells=max_cells,
        reorder_window=reorder_window,
    )
    operations = _compare_relative_timing(operations, left, right)
    differences = tuple(
        _difference(operation, left, right)
        for operation in operations
        if operation.classification != "unchanged"
    )
    primary = next((operation for operation in operations if operation.cost > 0), None)
    if primary is None:
        return Comparison(differences, None, (), 0.0, None)

    earliest = (
        primary.candidate_index
        if primary.candidate_index is not None
        else primary.baseline_index
    )
    candidate_start = _downstream_start(operations, primary, len(right))
    baseline_cause = (
        left[primary.baseline_index]
        if primary.baseline_index is not None
        else None
    )
    affected, downstream_basis = (
        _causal_descendants(
            right,
            primary.candidate_index,
            baseline_cause,
            candidate_start,
        )
        if candidate_start < len(right)
        else ((), "none")
    )
    affected_events = [_event(right[index]) for index in affected]
    primary_difference = _difference(primary, left, right)
    attribution = {
        "earliest_divergence": earliest,
        "classification": primary.classification,
        "baseline_index": primary.baseline_index,
        "candidate_index": primary.candidate_index,
        "evidence": {
            "baseline": primary_difference.baseline,
            "candidate": primary_difference.candidate,
        },
        "downstream_basis": downstream_basis,
        "affected_candidate_indices": list(affected),
        "affected_candidate_events": affected_events,
    }
    score = sum(operation.cost for operation in operations) / max(len(left), len(right), 1)
    return Comparison(differences, earliest, affected, score, attribution)
