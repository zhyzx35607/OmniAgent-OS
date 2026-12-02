"""Bounded sequence alignment and regression attribution."""

from __future__ import annotations

from typing import Any

from .model import Comparison, Difference, IdentityRules, NormalizedAction, normalize

_DEFAULT_RULES = IdentityRules()


def _event(a: NormalizedAction) -> dict[str, Any]:
    return {
        "index": a.index,
        "kind": a.kind,
        "agent": a.agent,
        "step": a.step,
        "tool": a.tool,
        "outcome": a.outcome,
        "elapsed": a.elapsed,
        "resources": a.resources,
    }


def compare_records(
    baseline: list[dict[str, Any]],
    candidate: list[dict[str, Any]],
    *,
    rules: IdentityRules = _DEFAULT_RULES,
    max_cells: int = 2_000_000,
    reorder_window: int = 8,
) -> Comparison:
    left, right = normalize(baseline, rules), normalize(candidate, rules)
    n, m = len(left), len(right)
    if (n + 1) * (m + 1) > max_cells:
        raise ValueError("trace alignment exceeds max_cells")
    # Levenshtein alignment, deterministic tie order: match/substitute, delete, insert.
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    back = [[""] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0], back[i][0] = i, "delete"
    for j in range(1, m + 1):
        dp[0][j], back[0][j] = j, "insert"
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            sub = dp[i - 1][j - 1] + (left[i - 1].identity != right[j - 1].identity)
            options = [
                (sub, "match" if left[i - 1].identity == right[j - 1].identity else "substitute"),
                (dp[i - 1][j] + 1, "delete"),
                (dp[i][j - 1] + 1, "insert"),
            ]
            dp[i][j], back[i][j] = min(
                options,
                key=lambda p: (p[0], {"match": 0, "substitute": 0, "delete": 1, "insert": 2}[p[1]]),
            )
    ops = []
    i, j = n, m
    while i or j:
        op = back[i][j]
        if op in {"match", "substitute"}:
            ops.append((op, i - 1, j - 1))
            i -= 1
            j -= 1
        elif op == "delete":
            ops.append((op, i - 1, None))
            i -= 1
        else:
            ops.append((op, None, j - 1))
            j -= 1
    ops.reverse()
    # Pair identity-preserving crossings directly, including DP paths represented as
    # substitutions when repeated event classes obscure an insertion/deletion pair.
    differences: list[Difference] = []
    used: set[int] = set()
    baseline_positions = {action.identity: index for index, action in enumerate(left)}
    candidate_positions = {action.identity: index for index, action in enumerate(right)}
    reordered_pairs: set[tuple[int, int]] = set()
    for identity, baseline_index in baseline_positions.items():
        candidate_index = candidate_positions.get(identity)
        if candidate_index is not None and baseline_index != candidate_index:
            crossed = any(
                (baseline_index - other_baseline) * (candidate_index - other_candidate) < 0
                for other_identity, other_baseline in baseline_positions.items()
                if other_identity != identity
                and (other_candidate := candidate_positions.get(other_identity)) is not None
            )
            if crossed:
                a, b = left[baseline_index], right[candidate_index]
                differences.append(
                    Difference(
                        "reordered", baseline_index, candidate_index, _event(a), _event(b), 0.0
                    )
                )
                reordered_pairs.add((baseline_index, candidate_index))
    for k, (op, bi, _ci) in enumerate(ops):
        if op != "delete" or k in used:
            continue
        a = left[bi]  # type: ignore[index]
        for q in range(k + 1, min(len(ops), k + reorder_window + 1)):
            other, bj, cj = ops[q]
            if other != "insert" or q in used:
                continue
            b = right[cj]  # type: ignore[index]
            if (
                a.identity == b.identity
                and a.index != b.index
                and not set(a.dependencies) & {b.step}
                and not set(b.dependencies) & {a.step}
            ):
                used.update((k, q))
                differences.append(
                    Difference("reordered", a.index, b.index, _event(a), _event(b), 0.0)
                )
                break
    for k, (op, bi, ci) in enumerate(ops):
        if op == "match" or k in used or (bi, ci) in reordered_pairs:
            continue
        a = left[bi] if bi is not None else None
        b = right[ci] if ci is not None else None
        classification = "substitution" if op == "substitute" else op
        # Equal actions with differing outcome are behavioral substitutions.
        if (
            a
            and b
            and a.identity == b.identity
            and (a.outcome != b.outcome or a.resources != b.resources or a.elapsed != b.elapsed)
        ):
            classification = "substitution"
        severity = 1.0 if classification in {"substitution", "delete", "insert"} else 0.0
        differences.append(
            Difference(
                classification, bi, ci, _event(a) if a else None, _event(b) if b else None, severity
            )
        )
    differences.sort(
        key=lambda d: (
            min(x for x in (d.baseline_index, d.candidate_index) if x is not None),
            d.classification,
        )
    )
    causal = next((d for d in differences if d.severity > 0), None)
    earliest = min(
        (
            x
            for d in differences
            if d.severity
            for x in (d.baseline_index, d.candidate_index)
            if x is not None
        ),
        default=None,
    )
    affected = (
        tuple(range(causal.candidate_index + 1, m))
        if causal and causal.candidate_index is not None
        else ()
    )
    score = sum(d.severity for d in differences) / max(n, m, 1)
    return Comparison(tuple(differences), earliest, affected, score)
