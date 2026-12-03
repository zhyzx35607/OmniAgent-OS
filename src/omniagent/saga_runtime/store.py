"""Durable saga event sequence and transition-checked replay."""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import RLock
from typing import Any

from .model import MAX_JSON_BYTES, Saga, bounded_json, canonical

MAX_EVENTS = 10_000
_TRANSITIONS = {
    None: {"started"},
    "pending": {"executing"},
    "executing": {"succeeded", "retryable_failure", "failed"},
    "retryable_failure": {"executing", "operator_intervention"},
    "succeeded": {"compensating"},
    "compensating": {"compensated", "compensation_failed"},
    "compensation_failed": {"compensating", "operator_intervention"},
    "failed": {"operator_intervention"},
    "operator_intervention": {"executing", "compensating", "compensated"},
    "compensated": set(),
}


class SagaLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._idempotency: dict[str, str] = {}
        self.state = self.replay()

    def replay(self) -> dict[str, Any]:
        state: dict[str, Any] = {"saga": None, "steps": {}, "sequence": 0,
                                 "compensating": False, "terminal": False}
        seen: dict[str, str] = {}
        if not self.path.exists():
            return state
        if self.path.stat().st_size > MAX_EVENTS * MAX_JSON_BYTES:
            raise ValueError("saga log exceeds size limit")
        with self.path.open(encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, 1):
                try:
                    if not line.endswith("\n"):
                        raise ValueError("incomplete event line")
                    if len(line.encode("utf-8")) > MAX_JSON_BYTES:
                        raise ValueError("event exceeds size limit")
                    event = json.loads(line)
                    key = event.get("idempotency_key") if isinstance(event, dict) else None
                    if key is not None:
                        if not isinstance(key, str) or not key:
                            raise ValueError("invalid event idempotency key")
                        fingerprint = canonical({"version": event["version"],
                                                 "kind": event["kind"], "data": event["data"]})
                        if key in seen:
                            if seen[key] != fingerprint:
                                raise ValueError("idempotency key reused for different event")
                            continue
                        seen[key] = fingerprint
                    self._apply(state, event)
                except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                    raise ValueError(f"invalid saga event at line {line_number}: {exc}") from exc
        self._idempotency = seen
        return state

    def append(
        self, kind: str, data: dict[str, Any], idempotency_key: str | None = None
    ) -> dict[str, Any]:
        with self._lock:
            self.state = self.replay()
            if self.state["terminal"]:
                raise ValueError("terminal saga cannot be mutated")
            if idempotency_key is not None:
                prior = self._idempotency.get(idempotency_key)
                fingerprint = canonical({"version": 1, "kind": kind, "data": data})
                if prior is not None:
                    if prior != fingerprint:
                        raise ValueError("idempotency key reused for different event")
                    return {"version": 1, "sequence": self.state["sequence"], "kind": kind,
                            "data": data, "idempotency_key": idempotency_key}
            event = {"version": 1, "sequence": self.state["sequence"] + 1,
                     "kind": kind, "data": data}
            if idempotency_key is not None:
                event["idempotency_key"] = idempotency_key
            candidate = json.loads(json.dumps(self.state))
            self._apply(candidate, event)
            line = canonical(event) + "\n"
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line)
                stream.flush()
                os.fsync(stream.fileno())
            self.state = candidate
            if idempotency_key is not None:
                self._idempotency[idempotency_key] = canonical({"version": 1, "kind": kind,
                                                                 "data": data})
            return event

    @staticmethod
    def _apply(state: dict[str, Any], event: Any) -> None:
        if not isinstance(event, dict) or set(event) not in (
                {"version", "sequence", "kind", "data"},
                {"version", "sequence", "kind", "data", "idempotency_key"}):
            raise ValueError("invalid event fields")
        if (type(event["version"]) is not int or event["version"] != 1
                or type(event["sequence"]) is not int
                or event["sequence"] != state["sequence"] + 1):
            raise ValueError("invalid event version or sequence")
        data, kind = event["data"], event["kind"]
        if not isinstance(data, dict) or not isinstance(kind, str):
            raise ValueError("invalid event data")
        bounded_json(data)
        if kind == "saga.started":
            if state["saga"] is not None or set(data) != {"saga"}:
                raise ValueError("duplicate or malformed saga start")
            saga = Saga.from_dict(data["saga"])
            state["saga"] = saga.to_dict()
            state["steps"] = {step.step_id: {"status": "pending", "attempts": 0,
                                     "outcome": None, "compensation_outcome": None}
                              for step in saga.steps}
        elif kind == "compensation.started":
            if (state["saga"] is None or data or state["compensating"]
                    or any(step["status"] in {"pending", "executing", "retryable_failure"}
                           for step in state["steps"].values())):
                raise ValueError("invalid compensation start")
            state["compensating"] = True
        elif kind == "step.transition":
            if state["saga"] is None or set(data) != {"step_id", "to", "outcome"}:
                raise ValueError("malformed step transition")
            step_id, target = data["step_id"], data["to"]
            if state["terminal"]:
                raise ValueError("terminal saga cannot be mutated")
            if step_id not in state["steps"]:
                raise ValueError("unknown step")
            step = state["steps"][step_id]
            previous = step["status"]
            if not isinstance(target, str) or target not in _TRANSITIONS[previous]:
                raise ValueError(f"invalid step transition {previous} -> {target}")
            if target == "executing":
                if state["compensating"] or any(
                    x["status"] != "succeeded" for key, x in state["steps"].items()
                    if list(state["steps"]).index(key) < list(state["steps"]).index(step_id)
                ):
                    raise ValueError("step execution is out of order")
                step["attempts"] += 1
            if target == "compensating":
                if not state["compensating"]:
                    raise ValueError("compensation phase has not started")
                order = list(state["steps"])
                if any(state["steps"][other]["status"] == "succeeded"
                       for other in order[order.index(step_id) + 1:]):
                    raise ValueError("compensation must run in reverse order")
                if any(state["steps"][other]["status"] in
                       {"compensation_failed", "compensating"}
                       for other in order[:order.index(step_id)]):
                    raise ValueError("compensation must finish in reverse order")
            outcome = data["outcome"]
            if target in {"succeeded", "retryable_failure", "failed", "compensated",
                          "compensation_failed", "operator_intervention"}:
                canonical(outcome)
                if target in {"succeeded", "retryable_failure", "failed"}:
                    step["outcome"] = outcome
                elif target in {"compensated", "compensation_failed"}:
                    step["compensation_outcome"] = outcome
            elif outcome is not None:
                raise ValueError("outcome must be null when starting an operation")
            step["status"] = target
            if target == "compensated" and all(
                    item["status"] in {"compensated", "pending", "failed"}
                    for item in state["steps"].values()):
                state["terminal"] = True
        else:
            raise ValueError("unknown saga event")
        state["sequence"] = event["sequence"]

    def start(self, saga: Saga, idempotency_key: str | None = None) -> None:
        self.append("saga.started", {"saga": saga.to_dict()}, idempotency_key)

    def transition(self, step_id: str, target: str, outcome: Any = None,
                   idempotency_key: str | None = None) -> None:
        self.append("step.transition", {"step_id": step_id, "to": target, "outcome": outcome},
                    idempotency_key)

    def begin_compensation(self, idempotency_key: str | None = None) -> None:
        self.append("compensation.started", {}, idempotency_key)

    def operator_intervention(self, step_id: str, outcome: Any = None) -> None:
        """Record an explicit operator decision for a failed or uncertain step."""
        self.transition(step_id, "operator_intervention", outcome)

    def recovery_actions(self) -> list[dict[str, str]]:
        steps = self.state["steps"]
        if self.state["compensating"]:
            for step_id, step in reversed(list(steps.items())):
                if step["status"] in {"succeeded", "compensation_failed", "compensating"}:
                    return [{"step_id": step_id, "action": "compensate"}]
            return []
        for step_id, step in steps.items():
            if step["status"] in {"pending", "retryable_failure", "executing"}:
                return [{"step_id": step_id, "action": "execute"}]
            if step["status"] == "failed":
                return [{"step_id": step_id, "action": "operator_intervention"}]
        return []
