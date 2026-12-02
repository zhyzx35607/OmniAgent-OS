"""Authorization boundary for tool handlers with append-only decision records."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .policy import Capability, Decision, Policy, evaluate


@dataclass(frozen=True)
class InvocationRequest:
    invocation_id: str
    subject: str
    capability: Capability
    payload: Any


@dataclass(frozen=True)
class DecisionRecord:
    invocation_id: str
    subject: str
    capability: Capability
    allowed: bool
    reason: str
    matched_grants: tuple[str, ...]
    decided_at: float

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["capability"] = asdict(self.capability)
        return value


class CapabilityDenied(PermissionError):
    def __init__(self, decision: Decision):
        self.decision = decision
        super().__init__(decision.reason)


class CapabilityBroker:
    def __init__(self, policy: Policy, *, decision_log: str | Path | None = None,
                 clock: Callable[[], float] = time.time):
        self.policy = policy
        self.decision_log = Path(decision_log) if decision_log is not None else None
        self.clock = clock
        self._records: list[DecisionRecord] = []
        self._lock = threading.Lock()

    @property
    def decisions(self) -> tuple[DecisionRecord, ...]:
        with self._lock:
            return tuple(self._records)

    def invoke(self, request: InvocationRequest, handler: Callable[[Any], Any]) -> Any:
        now = self.clock()
        decision = evaluate(self.policy, request.subject, request.capability, now)
        record = DecisionRecord(request.invocation_id, request.subject, request.capability,
                                decision.allowed, decision.reason, decision.matched_grants, now)
        self._record(record)
        if not decision.allowed:
            raise CapabilityDenied(decision)
        return handler(request.payload)

    def _record(self, record: DecisionRecord) -> None:
        encoded = json.dumps(record.to_dict(), sort_keys=True, separators=(",", ":"),
                             allow_nan=False)
        with self._lock:
            if self.decision_log is not None:
                self.decision_log.parent.mkdir(parents=True, exist_ok=True)
                with self.decision_log.open("a", encoding="utf-8") as stream:
                    stream.write(encoded + "\n")
                    stream.flush()
            self._records.append(record)
