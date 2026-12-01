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
                (item, item._ledger.limits[resource] - item._ledger.consumed[resource])
                for item in nodes
                if amount > item._ledger.limits[resource] - item._ledger.consumed[resource]
            ]
            if shortages:
                # Attribute the first constraining boundary, closest to the consumer.
                failed, remaining = shortages[0]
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

    def record_wall_time(self, elapsed_ms: int) -> None:
        self.reserve("wall_time_ms", elapsed_ms)

    def snapshot(self) -> BudgetSnapshot:
        with self._root._lock:
            limits = dict(self._ledger.limits)
            consumed = dict(self._ledger.consumed)
            return BudgetSnapshot(self.owner, limits, consumed,
                                  {key: limits[key] - consumed[key] for key in RESOURCES})

    def report(self) -> dict[str, object]:
        snap = self.snapshot()
        with self._root._lock:
            children = [self._children[key].report() for key in sorted(self._children)]
        return {"owner": self.owner, "limits": snap.limits, "consumed": snap.consumed,
                "remaining": snap.remaining, "children": children}

    def _walk(self) -> list[BudgetTree]:
        result = [self]
        for key in sorted(self._children):
            result.extend(self._children[key]._walk())
        return result
