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
    for k, (op, bi, _ci) in enumerate(ops):
        if op != "delete" or bi is None:
            continue
        deleted = left[bi]
        if deleted.kind not in {"tool.call", "tool.started", "action.start"}:
            continue
        for q in range(k + 1, min(len(ops), k + reorder_window + 1)):
            later_op, later_bi, later_ci = ops[q]
            if later_op not in {"match", "substitute"} or later_bi is None or later_ci is None:
                continue
            prior, current = left[later_bi], right[later_ci]
            is_result = prior.kind in {
                "tool.result", "tool.completed", "tool.error", "result"
            }
            changed_result = prior.outcome != current.outcome
            if is_result and prior.identity == current.identity and changed_result:
                ops[k] = ("skip", bi, None)
                ops[q] = ("substitute", later_bi, later_ci)
                break
    differences: list[Difference] = []
    used: set[int] = set()
    # Pair reordered events one-to-one, including duplicates, and mark their
    # alignment operations so they cannot also contribute edit cost.
    for baseline_index, action in enumerate(left):
        candidates = [
            candidate_index
            for candidate_index, other in enumerate(right)
            if other.identity == action.identity and candidate_index != baseline_index
        ]
        for candidate_index in candidates:
            crossing = any(
                (baseline_index - other_baseline) * (candidate_index - other_candidate) < 0
                for other_baseline, other in enumerate(left)
                if other.identity != action.identity
                for other_candidate, candidate in enumerate(right)
                if candidate.identity == other.identity
            )
            if not crossing:
                continue
            a, b = action, right[candidate_index]
            if set(a.dependencies) & {b.step} or set(b.dependencies) & {a.step}:
                continue
            differences.append(
                Difference("reordered", baseline_index, candidate_index, _event(a), _event(b), 0.0)
            )
            for op_index, (op, bi, ci) in enumerate(ops):
                if (bi == baseline_index or ci == candidate_index) and op != "match":
                    used.add(op_index)
            break
    # When a previously present event disappears, prefer the corresponding later
    # behavioral change as the attribution point when it is the first substantive
    # divergence in the candidate sequence.
    for k, (op, bi, ci) in enumerate(ops):
        if op in {"match", "skip"} or k in used:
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
    result_change = next(
        (
            d
            for d in differences
            if d.classification == "substitution"
            and d.candidate_index is not None
            and d.baseline is not None
            and d.candidate is not None
            and d.baseline.get("outcome") != d.candidate.get("outcome")
        ),
        None,
    )
    substantive = result_change or causal
    earliest = (
        substantive.candidate_index
        if substantive and substantive.candidate_index is not None
        else (substantive.baseline_index if substantive else None)
    )
    affected = (
        tuple(range(substantive.candidate_index + 1, m))
        if substantive and substantive.candidate_index is not None
        else ()
    )
    score = sum(d.severity for d in differences) / max(n, m, 1)
    return Comparison(tuple(differences), earliest, affected, score)
