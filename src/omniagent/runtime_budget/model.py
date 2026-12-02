"""Atomic hierarchical budgets. Reservations debit every ancestor exactly once."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Literal

Resource = Literal["wall_time_ms", "model_tokens", "tool_calls", "child_agents"]
RESOURCES: tuple[Resource, ...] = ("wall_time_ms", "model_tokens", "tool_calls", "child_agents")


@dataclass(frozen=True)
class BudgetLimits:
    wall_time_ms: int
    model_tokens: int
    tool_calls: int
    child_agents: int

    def __post_init__(self) -> None:
        for name in RESOURCES:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")

    def to_dict(self) -> dict[str, int]:
        return {resource: getattr(self, resource) for resource in RESOURCES}


@dataclass(frozen=True)
class BudgetSnapshot:
    owner: str
    limits: dict[str, int]
    consumed: dict[str, int]
    remaining: dict[str, int]
    reserved: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Reservation:
    """An immutable request for resources held until it is settled or released."""

    reservation_id: str
    owner: str
    amounts: dict[str, int]


@dataclass(frozen=True)
class BudgetPolicy:
    """Typed run policy, with optional monotonic deadline in nanoseconds."""

    limits: BudgetLimits
    deadline_ns: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.limits, BudgetLimits):
            raise TypeError("limits must be a BudgetLimits instance")
        if self.deadline_ns is not None and (
            type(self.deadline_ns) is not int or self.deadline_ns < 0
        ):
            raise ValueError("deadline_ns must be a nonnegative integer")


@dataclass(frozen=True)
class BudgetEvent:
    kind: str
    owner: str
    resource: str | None = None
    requested: int | None = None
    remaining: int | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {"kind": self.kind, "owner": self.owner, "resource": self.resource,
                "requested": self.requested, "remaining": self.remaining, "reason": self.reason}


class BudgetExceeded(RuntimeError):
    def __init__(self, owner: str, resource: Resource, requested: int, remaining: int):
        self.owner, self.resource = owner, resource
        self.requested, self.remaining = requested, remaining
        detail = f"{owner} exhausted {resource}: requested {requested}, remaining {remaining}"
        super().__init__(detail)

    def to_dict(self) -> dict[str, object]:
        return {"owner": self.owner, "limit": self.resource, "requested": self.requested,
                "remaining": self.remaining}


class CancellationToken:
    """A parent-linked cancellation token; descendants observe cancellation immediately."""

    def __init__(self, parent: CancellationToken | None = None) -> None:
        self._event = threading.Event()
        self._parent = parent
        self._reason: str | None = None

    def cancel(self, reason: str = "requested") -> None:
        self._reason = reason
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set() or bool(self._parent and self._parent.cancelled)

    @property
    def reason(self) -> str | None:
        return self._reason or (self._parent.reason if self._parent else None)

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise RuntimeError(f"cancelled: {self.reason}")


@dataclass
class _Ledger:
    limits: dict[str, int]
    consumed: dict[str, int] = field(default_factory=lambda: dict.fromkeys(RESOURCES, 0))
    reserved: dict[str, int] = field(default_factory=lambda: dict.fromkeys(RESOURCES, 0))


class BudgetTree:
    """A run-scoped ledger shared by nodes; all ancestor debits are one atomic operation."""

    def __init__(self, owner: str, limits: BudgetLimits, *, parent: BudgetTree | None = None,
                 _root: BudgetTree | None = None) -> None:
        if not owner:
            raise ValueError("owner must be non-empty")
        self.owner = owner
        self._ledger = _Ledger(limits.to_dict())
        self.parent = parent
        self._root = _root or self
        self.cancellation = CancellationToken(parent.cancellation if parent else None)
        self.events: list[BudgetEvent] = []
        self._reservations: dict[str, tuple[dict[str, int], list[BudgetTree], BudgetTree]] = {}
        self._completed: dict[str, tuple[str, dict[str, int]]] = {}
        self._children: dict[str, BudgetTree] = {}
        if parent is not None:
            with self._root._lock:
                if owner in parent._children:
                    raise ValueError(f"duplicate child owner {owner!r}")
                parent._children[owner] = self
        if parent is None:
            self._lock = threading.RLock()

    def child(self, owner: str, limits: BudgetLimits) -> BudgetTree:
        self.cancellation.raise_if_cancelled()
        if not owner:
            raise ValueError("owner must be non-empty")
        with self._root._lock:
            if owner in self._children:
                raise ValueError(f"duplicate child owner {owner!r}")
            self.reserve("child_agents", 1)
            child = BudgetTree(owner, limits, parent=self, _root=self._root)
        self.events.append(BudgetEvent("agent.started", owner))
        return child

    def reserve(self, resource: Resource, amount: int = 1) -> None:
        if resource not in RESOURCES:
            raise ValueError(f"unknown resource {resource!r}")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError("reservation amount must be a nonnegative integer")
        self.cancellation.raise_if_cancelled()
        nodes: list[BudgetTree] = []
        node: BudgetTree | None = self
        while node:
            nodes.append(node)
            node = node.parent
        with self._root._lock:
            shortages = [
                (item, item, item._ledger.limits[resource] - item._ledger.consumed[resource]
                 - item._ledger.reserved[resource])
                for item in nodes
                if amount > item._ledger.limits[resource] - item._ledger.consumed[resource]
                - item._ledger.reserved[resource]
            ]
            if shortages:
                # Attribute the first constraining boundary, closest to the consumer.
                failed, _, remaining = shortages[0]
                failure = BudgetExceeded(failed.owner, resource, amount, remaining)
                event = BudgetEvent("run.budget_exhausted", failed.owner, resource, amount,
                                    remaining, "limit_exceeded")
                self._root.events.append(event)
                for descendant in self._root._walk():
                    descendant.cancellation.cancel(f"budget_exhausted:{resource}")
                self._root.events.append(BudgetEvent("run.cancelled", self._root.owner,
                                                     resource, amount, remaining,
                                                     "budget_exhausted"))
                raise failure
            for item in nodes:
                item._ledger.consumed[resource] += amount

    def reserve_many(self, reservation_id: str, amounts: dict[str, int]) -> Reservation:
        """Atomically hold several resource dimensions against this owner and ancestors."""
        if not isinstance(reservation_id, str) or not reservation_id:
            raise ValueError("reservation_id must be non-empty")
        if not isinstance(amounts, dict) or set(amounts) - set(RESOURCES):
            raise ValueError("amounts contain an unknown resource")
        values = dict.fromkeys(RESOURCES, 0)
        for resource, amount in amounts.items():
            if type(amount) is not int or amount < 0:
                raise ValueError("reservation amounts must be nonnegative integers")
            values[resource] = amount
        self.cancellation.raise_if_cancelled()
        nodes: list[BudgetTree] = []
        node: BudgetTree | None = self
        while node is not None:
            nodes.append(node)
            node = node.parent
        with self._root._lock:
            already_active = reservation_id in self._root._reservations
            already_completed = reservation_id in self._root._completed
            if already_active or already_completed:
                raise ValueError("reservation_id has already been used")
            for item in nodes:
                for resource in RESOURCES:
                    available = (item._ledger.limits[resource] - item._ledger.consumed[resource]
                                 - item._ledger.reserved[resource])
                    if values[resource] > available:
                        error = BudgetExceeded(item.owner, resource, values[resource], available)
                        self._root.events.append(BudgetEvent(
                            "budget.admission_rejected", item.owner, resource,
                            values[resource], available, "limit_exceeded"))
                        raise error
            for item in nodes:
                for resource in RESOURCES:
                    item._ledger.reserved[resource] += values[resource]
            self._root._reservations[reservation_id] = (values, nodes, self)
            self._root.events.append(BudgetEvent("budget.reserved", self.owner,
                                                 reason=reservation_id))
        return Reservation(reservation_id, self.owner, values)

    def settle(self, reservation_id: str, actual: dict[str, int]) -> None:
        """Commit actual usage and return any unused portion of a reservation."""
        values = dict.fromkeys(RESOURCES, 0)
        if not isinstance(actual, dict) or set(actual) - set(RESOURCES):
            raise ValueError("actual usage contains an unknown resource")
        for resource, amount in actual.items():
            if type(amount) is not int or amount < 0:
                raise ValueError("actual usage must be nonnegative integers")
            values[resource] = amount
        with self._root._lock:
            entry = self._root._reservations.get(reservation_id)
            if entry is None:
                if self._root._completed.get(reservation_id) == ("settled", values):
                    return
                raise ValueError("unknown or already completed reservation")
            reserved, nodes, creator = entry
            if creator is not self:
                raise ValueError("reservation owner mismatch")
            for resource in RESOURCES:
                if values[resource] > reserved[resource]:
                    # This hold is released by settlement, so include it in the
                    # headroom available for an atomic actual-usage adjustment.
                    for item in nodes:
                        available = (
                            item._ledger.limits[resource]
                            - item._ledger.consumed[resource]
                            - item._ledger.reserved[resource]
                            + reserved[resource]
                        )
                        if values[resource] > available:
                            raise BudgetExceeded(
                                item.owner, resource, values[resource], available
                            )
            for item in nodes:
                for resource in RESOURCES:
                    item._ledger.reserved[resource] -= reserved[resource]
                    item._ledger.consumed[resource] += values[resource]
            del self._root._reservations[reservation_id]
            self._root._completed[reservation_id] = ("settled", values)
            self._root.events.append(BudgetEvent("budget.settled", self.owner,
                                                 reason=reservation_id))

    def release(self, reservation_id: str) -> None:
        with self._root._lock:
            entry = self._root._reservations.get(reservation_id)
            if entry is None:
                if self._root._completed.get(reservation_id, (None,))[0] == "released":
                    return
                raise ValueError("unknown or already completed reservation")
            amounts, nodes, creator = entry
            if creator is not self:
                raise ValueError("reservation owner mismatch")
            for item in nodes:
                for resource in RESOURCES:
                    item._ledger.reserved[resource] -= amounts[resource]
            del self._root._reservations[reservation_id]
            self._root._completed[reservation_id] = ("released", dict.fromkeys(RESOURCES, 0))
            self._root.events.append(BudgetEvent("budget.released", self.owner,
                                                 reason=reservation_id))

    def record_wall_time(self, elapsed_ms: int) -> None:
        self.reserve("wall_time_ms", elapsed_ms)

    def snapshot(self) -> BudgetSnapshot:
        with self._root._lock:
            limits = dict(self._ledger.limits)
            consumed = dict(self._ledger.consumed)
            reserved = dict(self._ledger.reserved)
            return BudgetSnapshot(self.owner, limits, consumed,
                                  {key: limits[key] - consumed[key] - reserved[key]
                                   for key in RESOURCES}, reserved)

    def report(self) -> dict[str, object]:
        snap = self.snapshot()
        with self._root._lock:
            children = [self._children[key].report() for key in sorted(self._children)]
        return {"owner": self.owner, "limits": snap.limits, "consumed": snap.consumed,
                "reserved": snap.reserved, "remaining": snap.remaining, "children": children}

    def _walk(self) -> list[BudgetTree]:
        result = [self]
        for key in sorted(self._children):
            result.extend(self._children[key]._walk())
        return result
