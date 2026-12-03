"""Immutable execution records for policy and tool-run trace attachment."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from .policy import Decision

ExecutionOutcome = Literal["denied", "succeeded", "failed", "timed_out", "cancelled"]
_OUTCOMES = frozenset({"denied", "succeeded", "failed", "timed_out", "cancelled"})
_MAX_DETAILS = 64
_MAX_DETAIL_STRING = 2048


def _freeze_details(details: Mapping[str, object]) -> Mapping[str, object]:
    if not isinstance(details, Mapping) or len(details) > _MAX_DETAILS:
        raise ValueError(f"details must be a mapping with at most {_MAX_DETAILS} entries")
    frozen: dict[str, object] = {}
    for key, value in details.items():
        if not isinstance(key, str) or not key or len(key) > 128:
            raise ValueError("detail keys must be nonempty strings of at most 128 characters")
        if isinstance(value, str):
            if len(value) > _MAX_DETAIL_STRING:
                raise ValueError("detail strings are too long")
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError("detail numbers must be finite")
        elif isinstance(value, int) and not isinstance(value, bool):
            if not -(2**63) <= value < 2**63:
                raise ValueError("detail integers must fit in a signed 64-bit value")
        elif value is not None and not isinstance(value, (bool, int)):
            raise ValueError("details support only JSON scalar values")
        frozen[key] = value
    return MappingProxyType(dict(sorted(frozen.items())))


@dataclass(frozen=True, slots=True)
class ExecutionRecord:
    """A bounded, JSON-safe policy decision and execution outcome.

    ``details`` is intended for non-secret execution facts such as an exit
    code, byte counts, truncation flags, timeout status, and cleanup status.
    Captured process output should remain in the invocation result rather than
    being copied into a long-lived trace record.
    """

    decision: Decision
    outcome: ExecutionOutcome
    started_at: float
    finished_at: float
    details: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.decision, Decision):
            raise ValueError("decision must be a Decision")
        if self.outcome not in _OUTCOMES:
            raise ValueError("outcome must be denied, succeeded, failed, timed_out, or cancelled")
        for label in ("started_at", "finished_at"):
            value = getattr(self, label)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise ValueError(f"{label} must be a finite timestamp")
            try:
                finite = math.isfinite(value)
            except OverflowError:
                finite = False
            if not finite:
                raise ValueError(f"{label} must be a finite timestamp")
        if self.finished_at < self.started_at:
            raise ValueError("finished_at must not precede started_at")
        if self.outcome == "denied" and self.decision.allowed:
            raise ValueError("a denied execution record requires a denied policy decision")
        object.__setattr__(self, "details", _freeze_details(self.details))

    @property
    def invocation_id(self) -> str:
        return self.decision.request.invocation_id

    @property
    def duration_seconds(self) -> float:
        return self.finished_at - self.started_at

    def to_dict(self) -> dict[str, object]:
        return {
            "decision": self.decision.to_dict(),
            "details": dict(self.details),
            "duration_seconds": self.duration_seconds,
            "finished_at": self.finished_at,
            "invocation_id": self.invocation_id,
            "outcome": self.outcome,
            "started_at": self.started_at,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True)

