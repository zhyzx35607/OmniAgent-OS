"""Deterministic compatibility and freshness decisions for recovery."""

from __future__ import annotations

from dataclasses import dataclass

from .model import RunCheckpoint, Step


@dataclass(frozen=True)
class RecoveryDecision:
    status: str
    resume_from: str | None
    completed_steps: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {"status": self.status, "resume_from": self.resume_from,
                "completed_steps": list(self.completed_steps),
                "diagnostics": list(self.diagnostics)}


def plan_recovery(checkpoint: RunCheckpoint, *, run_id: str, graph_fingerprint: str,
                  steps: tuple[Step, ...], now: float, max_age: float = 86400) -> RecoveryDecision:
    completed = checkpoint.completed_steps
    if checkpoint.run_id != run_id:
        return RecoveryDecision("incompatible", None, completed, ("run_id_mismatch",))
    if checkpoint.graph_fingerprint != graph_fingerprint or checkpoint.steps != steps:
        return RecoveryDecision(
            "incompatible", None, completed, ("execution_fingerprint_mismatch",)
        )
    age = now - checkpoint.committed_at
    if max_age < 0 or age < 0 or age > max_age:
        return RecoveryDecision("stale", None, completed, ("checkpoint_outside_recovery_window",))
    next_step = steps[len(completed)].step_id if len(completed) < len(steps) else None
    return RecoveryDecision("resumable", next_step, completed)


def corrupt_decision(error: Exception) -> RecoveryDecision:
    return RecoveryDecision("corrupt", None, (), (str(error),))
