"""Dependency-aware deterministic joins for parallel agent branches."""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class BranchState(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class JoinPolicy(StrEnum):
    ALL_SUCCESS = "all_success"
    QUORUM = "quorum"
    COLLECT_ALL = "collect_all"


@dataclass(frozen=True)
class Branch:
    branch_id: str
    dependencies: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.branch_id, str) or not self.branch_id:
            raise ValueError("branch_id must be a non-empty string")
        if len(set(self.dependencies)) != len(self.dependencies):
            raise ValueError("branch dependencies must be unique")


@dataclass(frozen=True)
class BranchOutcome:
    branch_id: str
    state: BranchState
    output: Any = None
    error: str | None = None


@dataclass(frozen=True)
class JoinResult:
    status: str
    policy: JoinPolicy
    required_successes: int
    outcomes: tuple[BranchOutcome, ...]
    partial: bool

    @property
    def outputs(self) -> tuple[tuple[str, Any], ...]:
        return tuple((outcome.branch_id, outcome.output) for outcome in self.outcomes
                     if outcome.state == BranchState.SUCCEEDED)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "policy": self.policy.value,
            "required_successes": self.required_successes,
            "partial": self.partial,
            "outputs": [{"branch_id": branch_id, "output": output}
                        for branch_id, output in self.outputs],
            "outcomes": [{"branch_id": item.branch_id, "state": item.state.value,
                          "output": item.output, "error": item.error}
                         for item in self.outcomes],
        }


class AgentJoin:
    """Collect branch outcomes and resolve a policy when dependencies are terminal."""

    def __init__(self, branches: tuple[Branch, ...] | list[Branch], *,
                 policy: JoinPolicy = JoinPolicy.ALL_SUCCESS, quorum: int | None = None,
                 timeout_seconds: float | None = None):
        self.branches = tuple(branches)
        identifiers = [branch.branch_id for branch in self.branches]
        if not self.branches or len(set(identifiers)) != len(identifiers):
            raise ValueError("join requires uniquely identified branches")
        known = set(identifiers)
        missing = sorted({dependency for branch in self.branches
                          for dependency in branch.dependencies if dependency not in known})
        if missing:
            raise ValueError(f"unknown branch dependencies: {missing}")
        self._validate_acyclic()
        self.policy = JoinPolicy(policy)
        if quorum is not None and (
            type(quorum) is not int or not 1 <= quorum <= len(self.branches)
        ):
            raise ValueError("quorum must be between 1 and branch count")
        self.required_successes = (len(self.branches) if self.policy == JoinPolicy.ALL_SUCCESS else
                                   quorum or 1 if self.policy == JoinPolicy.QUORUM else 0)
        if self.policy == JoinPolicy.QUORUM and quorum is None:
            raise ValueError("quorum policy requires a quorum count")
        if timeout_seconds is not None and (isinstance(timeout_seconds, bool) or
                not isinstance(timeout_seconds, (int, float)) or timeout_seconds < 0):
            raise ValueError("timeout_seconds must be non-negative")
        self._deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
        self._outcomes = {branch.branch_id: BranchOutcome(branch.branch_id, BranchState.PENDING)
                          for branch in self.branches}

    def record(self, branch_id: str, state: BranchState, *, output: Any = None,
               error: str | None = None) -> None:
        if branch_id not in self._outcomes:
            raise ValueError(f"unknown branch {branch_id!r}")
        state = BranchState(state)
        if state == BranchState.PENDING:
            raise ValueError("a recorded branch outcome must be terminal")
        current = self._outcomes[branch_id]
        if current.state != BranchState.PENDING:
            raise ValueError(f"branch {branch_id!r} already has a terminal outcome")
        dependencies = next(branch.dependencies for branch in self.branches
                            if branch.branch_id == branch_id)
        if any(self._outcomes[item].state != BranchState.SUCCEEDED for item in dependencies):
            raise ValueError(f"branch {branch_id!r} dependencies have not succeeded")
        self._outcomes[branch_id] = BranchOutcome(branch_id, state, output, error)

    def cancel_pending(self, branch_ids: set[str] | None = None) -> None:
        selected = set(self._outcomes) if branch_ids is None else branch_ids
        unknown = selected - self._outcomes.keys()
        if unknown:
            raise ValueError(f"unknown branches: {sorted(unknown)}")
        for branch_id in sorted(selected):
            if self._outcomes[branch_id].state == BranchState.PENDING:
                self._outcomes[branch_id] = BranchOutcome(branch_id, BranchState.CANCELLED)

    def result(self) -> JoinResult | None:
        if self._deadline is not None and time.monotonic() >= self._deadline:
            for branch_id, outcome in self._outcomes.items():
                if outcome.state == BranchState.PENDING:
                    self._outcomes[branch_id] = BranchOutcome(branch_id, BranchState.TIMED_OUT)
        self._skip_unrunnable()
        successes = sum(item.state == BranchState.SUCCEEDED for item in self._outcomes.values())
        pending = any(item.state == BranchState.PENDING for item in self._outcomes.values())
        if self.policy == JoinPolicy.ALL_SUCCESS and any(
                item.state in {BranchState.FAILED, BranchState.CANCELLED, BranchState.TIMED_OUT}
                for item in self._outcomes.values()):
            self._cancel_unrunnable()
            return self._build("failed")
        if self.policy == JoinPolicy.QUORUM:
            if successes >= self.required_successes:
                self._cancel_unneeded()
                return self._build("succeeded")
            possible = successes + sum(item.state == BranchState.PENDING
                                        for item in self._outcomes.values())
            if possible < self.required_successes:
                self._cancel_unrunnable()
                return self._build("failed")
        if pending:
            return None
        status = "succeeded" if (self.policy == JoinPolicy.COLLECT_ALL or
                                  successes >= self.required_successes) else "failed"
        return self._build(status)

    def _cancel_unneeded(self) -> None:
        for branch_id, outcome in self._outcomes.items():
            if outcome.state == BranchState.PENDING:
                self._outcomes[branch_id] = BranchOutcome(branch_id, BranchState.CANCELLED,
                                                          error="quorum_reached")

    def _cancel_unrunnable(self) -> None:
        for branch_id, outcome in self._outcomes.items():
            if outcome.state == BranchState.PENDING:
                self._outcomes[branch_id] = BranchOutcome(branch_id, BranchState.CANCELLED,
                                                          error="join_resolved")

    def _skip_unrunnable(self) -> None:
        changed = True
        while changed:
            changed = False
            for branch in self.branches:
                if self._outcomes[branch.branch_id].state != BranchState.PENDING:
                    continue
                if any(self._outcomes[item].state in {
                        BranchState.FAILED, BranchState.CANCELLED, BranchState.TIMED_OUT
                } for item in branch.dependencies):
                    self._outcomes[branch.branch_id] = BranchOutcome(
                        branch.branch_id, BranchState.CANCELLED, error="dependency_failed")
                    changed = True

    def _build(self, status: str) -> JoinResult:
        ordered = tuple(self._outcomes[branch.branch_id] for branch in self.branches)
        partial = status != "succeeded" or any(item.state != BranchState.SUCCEEDED
                                                for item in ordered)
        return JoinResult(status, self.policy, self.required_successes, ordered, partial)

    def _validate_acyclic(self) -> None:
        remaining = {branch.branch_id: set(branch.dependencies) for branch in self.branches}
        ready = sorted(key for key, dependencies in remaining.items() if not dependencies)
        visited = 0
        while ready:
            current = ready.pop(0)
            visited += 1
            for branch_id, dependencies in remaining.items():
                if current in dependencies:
                    dependencies.remove(current)
                    if not dependencies:
                        ready.append(branch_id)
                        ready.sort()
        if visited != len(remaining):
            raise ValueError("branch dependencies contain a cycle")
