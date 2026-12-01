"""Deterministic admission facade over the hierarchical runtime budget ledger."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..runtime_budget import BudgetEvent, BudgetExceeded, BudgetLimits, BudgetTree, Reservation


class ExhaustionReason(StrEnum):
    LIMIT_EXCEEDED = "limit_exceeded"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Decision:
    admitted: bool
    reservation: Reservation | None = None
    reason: ExhaustionReason | None = None
    owner: str | None = None
    resource: str | None = None
    requested: int | None = None
    remaining: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {"admitted": self.admitted,
                "reservation": self.reservation.reservation_id if self.reservation else None,
                "reason": self.reason.value if self.reason else None,
                "owner": self.owner, "resource": self.resource,
                "requested": self.requested, "remaining": self.remaining}


class BudgetEngine:
    """Atomic hierarchical reservations with cooperative run cancellation."""

    def __init__(self, run_id: str, limits: BudgetLimits, *, deadline_ms: int | None = None):
        if deadline_ms is not None and (type(deadline_ms) is not int or deadline_ms < 0):
            raise ValueError("deadline_ms must be a nonnegative integer")
        self.run = BudgetTree(run_id, limits)
        self.deadline_ms = deadline_ms
        self.now_ms = 0
        self.committed_results: dict[str, object] = {}

    def admit(self, owner: BudgetTree, reservation_id: str,
              amounts: dict[str, int], *, now_ms: int = 0) -> Decision:
        if type(now_ms) is not int or now_ms < self.now_ms:
            raise ValueError("now_ms must be a nondecreasing nonnegative integer")
        self.now_ms = now_ms
        if self.deadline_ms is not None and now_ms >= self.deadline_ms:
            self.run.cancellation.cancel("deadline_exceeded")
            self.run.events.append(BudgetEvent("budget.preempted", owner.owner,
                                               reason="deadline_exceeded"))
            return Decision(False, reason=ExhaustionReason.DEADLINE_EXCEEDED)
        try:
            reservation = owner.reserve_many(reservation_id, amounts)
        except BudgetExceeded as error:
            return Decision(False, reason=ExhaustionReason.LIMIT_EXCEEDED,
                            owner=error.owner, resource=error.resource,
                            requested=error.requested, remaining=error.remaining)
        except RuntimeError:
            return Decision(False, reason=ExhaustionReason.CANCELLED)
        return Decision(True, reservation=reservation)

    def checkpoint(self, *, now_ms: int | None = None) -> bool:
        if now_ms is not None:
            if type(now_ms) is not int or now_ms < self.now_ms:
                raise ValueError("now_ms must be a nondecreasing nonnegative integer")
            self.now_ms = now_ms
        if self.deadline_ms is not None and self.now_ms >= self.deadline_ms:
            self.run.cancellation.cancel("deadline_exceeded")
            return False
        return not self.run.cancellation.cancelled

    def commit_result(self, result_id: str, value: object) -> None:
        if not result_id:
            raise ValueError("result_id must be non-empty")
        self.committed_results.setdefault(result_id, value)

