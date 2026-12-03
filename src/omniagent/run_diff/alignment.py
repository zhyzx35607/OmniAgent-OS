"""Bounded deterministic alignment for normalized run actions."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .model import NormalizedAction

_REORDER_WORK_PER_CELL = 128


@dataclass(frozen=True, slots=True)
class AlignmentOp:
    """One action-level result from aligning two traces."""

    classification: str
    baseline_index: int | None
    candidate_index: int | None
    cost: float


def _same_semantics(left: NormalizedAction, right: NormalizedAction) -> bool:
    return left.identity == right.identity and left.semantic_key == right.semantic_key


def _dependent(left: NormalizedAction, right: NormalizedAction) -> bool:
    left_refs = _event_references(left)
    right_refs = _event_references(right)
    return bool(
        left_refs.intersection(right.dependencies)
        or right_refs.intersection(left.dependencies)
    )


def _event_references(action: NormalizedAction) -> set[str]:
    references = {action.step} if action.step else set()
    sources = [action.raw]
    for field in ("payload", "attributes"):
        nested = action.raw.get(field)
        if isinstance(nested, dict):
            sources.append(nested)
    stable_fields = (
        "step_id",
        "step",
        "task_step",
        "event_id",
        "span_id",
        "causal_id",
        "parent_id",
        "parent_span_id",
        "action_id",
        "call_id",
        "tool_call_id",
    )
    for source in sources:
        for field in stable_fields:
            value = source.get(field)
            if isinstance(value, (str, int)) and not isinstance(value, bool):
                references.add(str(value))
    return references


def _find_reorder_windows(
    baseline: Sequence[NormalizedAction],
    candidate: Sequence[NormalizedAction],
    max_width: int,
    unique_baseline: set[str],
    unique_candidate: set[str],
) -> dict[tuple[int, int], tuple[int, ...]]:
    candidate_windows: dict[tuple[str, ...], list[tuple[int, tuple[str, ...]]]] = {}
    for start in range(len(candidate)):
        for width in range(2, min(max_width, len(candidate) - start) + 1):
            window = candidate[start : start + width]
            identities = tuple(action.identity for action in window)
            if len(set(identities)) != width or any(
                identity not in unique_candidate or identity not in unique_baseline
                for identity in identities
            ):
                continue
            candidate_windows.setdefault(tuple(sorted(identities)), []).append(
                (start, identities)
            )

    reorders: dict[tuple[int, int], list[int]] = {}
    for start in range(len(baseline)):
        for width in range(2, min(max_width, len(baseline) - start) + 1):
            window = baseline[start : start + width]
            identities = tuple(action.identity for action in window)
            if len(set(identities)) != width or any(
                identity not in unique_baseline or identity not in unique_candidate
                for identity in identities
            ):
                continue
            matches = candidate_windows.get(tuple(sorted(identities)), ())
            for candidate_start, candidate_ids in matches:
                if identities == candidate_ids:
                    continue
                candidate_by_identity = {
                    action.identity: action
                    for action in candidate[candidate_start : candidate_start + width]
                }
                if any(
                    not _same_semantics(action, candidate_by_identity[action.identity])
                    for action in window
                ):
                    continue
                if any(
                    _dependent(left, right)
                    for offset, left in enumerate(window)
                    for right in window[offset + 1 :]
                ):
                    continue
                key = (start + width, candidate_start + width)
                reorders.setdefault(key, []).append(width)
    return {key: tuple(sorted(widths)) for key, widths in reorders.items()}


def align_actions(
    baseline: Sequence[NormalizedAction],
    candidate: Sequence[NormalizedAction],
    *,
    max_cells: int = 2_000_000,
    reorder_window: int = 8,
) -> list[AlignmentOp]:
    """Align normalized actions using bounded edit distance and safe reorders.

    Insertions, deletions, and substitutions each cost one. Exact semantic matches
    cost zero. A permutation of unique, pairwise-independent actions within the
    configured window also costs zero and is reported as reordered actions.
    """
    if type(max_cells) is not int or max_cells < 1:
        raise ValueError("max_cells must be positive")
    if type(reorder_window) is not int or reorder_window < 1:
        raise ValueError("reorder_window must be positive")

    n, m = len(baseline), len(candidate)
    if (n + 1) * (m + 1) > max_cells:
        raise ValueError("trace alignment exceeds max_cells")

    window_width = min(reorder_window, n, m)
    estimated_reorder_work = (n + m) * window_width**3
    # Reorder discovery checks each candidate window and pairwise dependencies.
    if estimated_reorder_work > max_cells * _REORDER_WORK_PER_CELL:
        raise ValueError("trace reorder detection exceeds work budget")

    # Counts prevent an ambiguous duplicate action from being paired as a move.
    baseline_counts: dict[str, int] = {}
    candidate_counts: dict[str, int] = {}
    for action in baseline:
        baseline_counts[action.identity] = baseline_counts.get(action.identity, 0) + 1
    for action in candidate:
        candidate_counts[action.identity] = candidate_counts.get(action.identity, 0) + 1
    unique_baseline = {identity for identity, count in baseline_counts.items() if count == 1}
    unique_candidate = {identity for identity, count in candidate_counts.items() if count == 1}
    reorder_windows = _find_reorder_windows(
        baseline,
        candidate,
        window_width,
        unique_baseline,
        unique_candidate,
    )

    distances = [[0] * (m + 1) for _ in range(n + 1)]
    back: list[list[tuple[str, int] | None]] = [
        [None] * (m + 1) for _ in range(n + 1)
    ]
    for i in range(1, n + 1):
        distances[i][0] = i
        back[i][0] = ("deletion", 1)
    for j in range(1, m + 1):
        distances[0][j] = j
        back[0][j] = ("insertion", 1)

    operation_priority = {
        "unchanged": 0,
        "substitution": 1,
        "reordered": 2,
        "deletion": 3,
        "insertion": 4,
    }
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            left = baseline[i - 1]
            right = candidate[j - 1]
            classification = "unchanged" if _same_semantics(left, right) else "substitution"
            choices = [
                (
                    distances[i - 1][j - 1] + (classification != "unchanged"),
                    operation_priority[classification],
                    classification,
                    1,
                ),
                (distances[i - 1][j] + 1, operation_priority["deletion"], "deletion", 1),
                (distances[i][j - 1] + 1, operation_priority["insertion"], "insertion", 1),
            ]

            for width in reorder_windows.get((i, j), ()):
                choices.append(
                    (
                        distances[i - width][j - width],
                        operation_priority["reordered"],
                        "reordered",
                        width,
                    )
                )

            distance, _priority, operation, width = min(choices, key=lambda item: item[:2])
            distances[i][j] = int(distance)
            back[i][j] = (operation, width)

    operations: list[AlignmentOp] = []
    i, j = n, m
    while i or j:
        entry = back[i][j]
        if entry is None:
            raise RuntimeError("trace alignment backpointer is missing")
        operation, width = entry
        if operation == "reordered":
            baseline_start, candidate_start = i - width, j - width
            for offset in range(width - 1, -1, -1):
                baseline_action = baseline[baseline_start + offset]
                matching_candidate_index = next(
                    candidate_position
                    for candidate_position in range(candidate_start, j)
                    if candidate[candidate_position].identity == baseline_action.identity
                )
                classification = (
                    "unchanged"
                    if offset == matching_candidate_index - candidate_start
                    else "reordered"
                )
                operations.append(
                    AlignmentOp(
                        classification,
                        baseline_action.index,
                        candidate[matching_candidate_index].index,
                        0.0,
                    )
                )
            i, j = baseline_start, candidate_start
        elif operation in {"unchanged", "substitution"}:
            operations.append(
                AlignmentOp(
                    operation,
                    baseline[i - 1].index,
                    candidate[j - 1].index,
                    float(operation == "substitution"),
                )
            )
            i -= 1
            j -= 1
        elif operation == "deletion":
            operations.append(AlignmentOp("deletion", baseline[i - 1].index, None, 1.0))
            i -= 1
        else:
            operations.append(AlignmentOp("insertion", None, candidate[j - 1].index, 1.0))
            j -= 1

    operations.reverse()
    return operations
