"""Hierarchical multidimensional run budgets with replayable reservations."""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Resource = Literal["tokens", "tool_calls", "wall_time_ms", "delegated_agents"]
RESOURCES: tuple[Resource, ...] = ("tokens", "tool_calls", "wall_time_ms", "delegated_agents")


def _values(raw: Mapping[str, int]) -> dict[str, int]:
    if not isinstance(raw, Mapping) or set(raw) - set(RESOURCES):
        raise ValueError(f"amounts must contain only {', '.join(RESOURCES)}")
    values = {name: raw.get(name, 0) for name in RESOURCES}
    if any(type(value) is not int or value < 0 for value in values.values()):
        raise ValueError("amounts must be nonnegative integers")
    return values


@dataclass(frozen=True)
class Budget:
    tokens: int = 0
    tool_calls: int = 0
    wall_time_ms: int = 0
    delegated_agents: int = 0

    def __post_init__(self) -> None:
        _values(self.to_dict())

    def to_dict(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in RESOURCES}


@dataclass(frozen=True)
class Scope:
    scope_id: str
    parent_id: str | None
    limits: Budget

    def __post_init__(self) -> None:
        if not isinstance(self.scope_id, str) or not self.scope_id:
            raise ValueError("scope_id must be non-empty")
        if self.parent_id == self.scope_id:
            raise ValueError("scope cannot be its own parent")
        if not isinstance(self.limits, Budget):
            raise TypeError("limits must be a Budget")


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    scope_id: str
    amounts: Mapping[str, int]

    def __post_init__(self) -> None:
        if not self.reservation_id or not self.scope_id:
            raise ValueError("reservation and scope ids must be non-empty")
        object.__setattr__(self, "amounts", _values(self.amounts))


@dataclass(frozen=True)
class Event:
    sequence: int
    kind: str
    scope_id: str
    reservation_id: str | None = None
    amounts: Mapping[str, int] | None = None
    limiting_scope: str | None = None
    resource: str | None = None
    requested: int | None = None
    remaining: int | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.amounts is not None:
            object.__setattr__(self, "amounts", _values(self.amounts))

    def to_dict(self) -> dict[str, object]:
        return {
            "sequence": self.sequence,
            "kind": self.kind,
            "scope_id": self.scope_id,
            "reservation_id": self.reservation_id,
            "amounts": dict(self.amounts) if self.amounts is not None else None,
            "limiting_scope": self.limiting_scope,
            "resource": self.resource,
            "requested": self.requested,
            "remaining": self.remaining,
            "reason": self.reason,
        }


class BudgetExhausted(RuntimeError):
    def __init__(self, scope_id: str, resource: Resource, requested: int, remaining: int):
        self.scope_id, self.resource = scope_id, resource
        self.requested, self.remaining = requested, remaining
        super().__init__(
            f"{scope_id} exhausted {resource}: requested {requested}, remaining {remaining}"
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "scope_id": self.scope_id,
            "resource": self.resource,
            "requested": self.requested,
            "remaining": self.remaining,
        }


class BudgetAllocator:
    """Thread-safe reservation ledger. All ancestor capacity changes are atomic."""

    def __init__(
        self,
        scopes: list[Scope] | tuple[Scope, ...],
        *,
        events: list[Event] | tuple[Event, ...] = (),
    ) -> None:
        self._lock = threading.RLock()
        self.scopes: dict[str, Scope] = {}
        for scope in scopes:
            if scope.scope_id in self.scopes:
                raise ValueError(f"duplicate scope {scope.scope_id!r}")
            self.scopes[scope.scope_id] = scope
        if not self.scopes:
            raise ValueError("at least one scope is required")
        for scope in self.scopes.values():
            if scope.parent_id is not None and scope.parent_id not in self.scopes:
                raise ValueError(f"unknown parent {scope.parent_id!r}")
            self._chain(scope.scope_id)
        self._reserved = {key: dict.fromkeys(RESOURCES, 0) for key in self.scopes}
        self._committed = {key: dict.fromkeys(RESOURCES, 0) for key in self.scopes}
        self._active: dict[str, tuple[str, dict[str, int]]] = {}
        self._completed: dict[str, tuple[str, dict[str, int]]] = {}
        self.events: list[Event] = []
        for event in events:
            self._apply(event)
            self.events.append(event)

    def _chain(self, scope_id: str) -> list[str]:
        result: list[str] = []
        current: str | None = scope_id
        while current is not None:
            if current in result:
                raise ValueError("scope hierarchy contains a cycle")
            result.append(current)
            current = self.scopes[current].parent_id
        return result

    def _remaining(self, scope_id: str) -> dict[str, int]:
        return {
            name: getattr(self.scopes[scope_id].limits, name)
            - self._reserved[scope_id][name]
            - self._committed[scope_id][name]
            for name in RESOURCES
        }

    def _emit(
        self,
        kind: str,
        scope_id: str,
        reservation_id: str | None = None,
        amounts: Mapping[str, int] | None = None,
        **details: object,
    ) -> Event:
        event = Event(len(self.events) + 1, kind, scope_id, reservation_id, amounts, **details)
        self._apply(event)
        self.events.append(event)
        return event

    def _apply(self, event: Event) -> None:
        if event.sequence != len(self.events) + 1 or event.scope_id not in self.scopes:
            raise ValueError("invalid event sequence or scope")
        values = _values(event.amounts or {})
        if event.kind in {"denied", "exhausted"}:
            return
        if event.kind == "reserved":
            if not event.reservation_id or event.reservation_id in self._active | self._completed:
                raise ValueError("reservation id must be unique")
            for owner in self._chain(event.scope_id):
                for resource in RESOURCES:
                    if values[resource] > self._remaining(owner)[resource]:
                        raise ValueError("replayed reservation exceeds budget")
                for resource in RESOURCES:
                    self._reserved[owner][resource] += values[resource]
            self._active[event.reservation_id] = (event.scope_id, values)
        elif event.kind in {"committed", "released"}:
            record = self._active.get(event.reservation_id or "")
            if record is None or record[0] != event.scope_id:
                raise ValueError("completion references unknown reservation")
            held = record[1]
            if event.kind == "committed" and any(values[r] > held[r] for r in RESOURCES):
                raise ValueError("commit exceeds reservation")
            for owner in self._chain(event.scope_id):
                for resource in RESOURCES:
                    self._reserved[owner][resource] -= held[resource]
                    if event.kind == "committed":
                        self._committed[owner][resource] += values[resource]
            del self._active[event.reservation_id]
            self._completed[event.reservation_id] = (event.kind, values)
        else:
            raise ValueError(f"unknown event kind {event.kind!r}")

    def reserve(
        self, reservation_id: str, scope_id: str, amounts: Mapping[str, int]
    ) -> Reservation:
        values = _values(amounts)
        if not isinstance(reservation_id, str) or not reservation_id:
            raise ValueError("reservation_id must be non-empty")
        with self._lock:
            if scope_id not in self.scopes:
                raise ValueError(f"unknown scope {scope_id!r}")
            previous = self._active.get(reservation_id)
            if previous == (scope_id, values):
                return Reservation(reservation_id, scope_id, values)
            if reservation_id in self._active or reservation_id in self._completed:
                raise ValueError("reservation_id has already been used")
            for owner in self._chain(scope_id):
                for resource in RESOURCES:
                    remaining = self._remaining(owner)[resource]
                    if values[resource] > remaining:
                        self._emit(
                            "denied",
                            scope_id,
                            reservation_id,
                            values,
                            limiting_scope=owner,
                            resource=resource,
                            requested=values[resource],
                            remaining=remaining,
                            reason="limit_exceeded",
                        )
                        raise BudgetExhausted(owner, resource, values[resource], remaining)
            self._emit("reserved", scope_id, reservation_id, values)
            return Reservation(reservation_id, scope_id, values)

    def commit(self, reservation_id: str, actual: Mapping[str, int]) -> Event:
        values = _values(actual)
        with self._lock:
            if reservation_id in self._completed:
                kind, prior = self._completed[reservation_id]
                if kind == "committed" and prior == values:
                    return next(
                        e
                        for e in self.events
                        if e.reservation_id == reservation_id and e.kind == "committed"
                    )
                raise ValueError("reservation_id already completed")
            record = self._active.get(reservation_id)
            if record is None:
                raise ValueError("unknown reservation")
            scope_id, held = record
            for resource in RESOURCES:
                if values[resource] > held[resource]:
                    for owner in self._chain(scope_id):
                        remaining = self._remaining(owner)[resource] + held[resource]
                        if values[resource] > remaining:
                            self._emit(
                                "exhausted",
                                scope_id,
                                reservation_id,
                                values,
                                limiting_scope=owner,
                                resource=resource,
                                requested=values[resource],
                                remaining=remaining,
                                reason="commit_exceeds_budget",
                            )
                            raise BudgetExhausted(owner, resource, values[resource], remaining)
            return self._emit("committed", scope_id, reservation_id, values)

    def release(self, reservation_id: str) -> Event:
        with self._lock:
            if reservation_id in self._completed:
                kind, _ = self._completed[reservation_id]
                if kind == "released":
                    return next(
                        e
                        for e in self.events
                        if e.reservation_id == reservation_id and e.kind == "released"
                    )
                raise ValueError("reservation_id already completed")
            record = self._active.get(reservation_id)
            if record is None:
                raise ValueError("unknown reservation")
            scope_id, held = record
            return self._emit("released", scope_id, reservation_id, held)

    def summary(self) -> dict[str, object]:
        with self._lock:
            scopes = {}
            for scope_id, scope in sorted(self.scopes.items()):
                scopes[scope_id] = {
                    "parent_id": scope.parent_id,
                    "limits": scope.limits.to_dict(),
                    "reserved": dict(self._reserved[scope_id]),
                    "committed": dict(self._committed[scope_id]),
                    "remaining": self._remaining(scope_id),
                }
            return {
                "scopes": scopes,
                "active_reservations": {
                    key: {"scope_id": value[0], "amounts": dict(value[1])}
                    for key, value in sorted(self._active.items())
                },
                "events": [event.to_dict() for event in self.events],
            }

    @classmethod
    def replay(
        cls, scopes: list[Scope] | tuple[Scope, ...], events: list[Event] | tuple[Event, ...]
    ) -> BudgetAllocator:
        return cls(scopes, events=events)

    def write_jsonl(self, path: str | Path) -> None:
        with self._lock, Path(path).open("w", encoding="utf-8") as output:
            for event in self.events:
                output.write(
                    json.dumps(event.to_dict(), sort_keys=True, separators=(",", ":")) + "\n"
                )
