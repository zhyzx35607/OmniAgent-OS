"""Deterministic, replayable hierarchical resource accounting."""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

DIMENSIONS = ("tokens", "requests", "cost_micros", "elapsed_ms", "compute_micros")
Dimension = str


def _amounts(values: Mapping[str, int]) -> dict[str, int]:
    if not isinstance(values, Mapping) or set(values) - set(DIMENSIONS):
        raise ValueError(f"amounts must contain only {', '.join(DIMENSIONS)}")
    result = {key: values.get(key, 0) for key in DIMENSIONS}
    if any(type(value) is not int or value < 0 for value in result.values()):
        raise ValueError("amounts must be nonnegative integers")
    if any(value > (1 << 63) - 1 for value in result.values()):
        raise OverflowError("amount exceeds signed 64-bit range")
    return result


@dataclass(frozen=True)
class Account:
    account_id: str
    parent_id: str | None
    limits: dict[str, int]

    def __post_init__(self) -> None:
        if not isinstance(self.account_id, str) or not self.account_id:
            raise ValueError("account_id must be non-empty")
        if self.parent_id == self.account_id:
            raise ValueError("account cannot be its own parent")
        object.__setattr__(self, "limits", MappingProxyType(_amounts(self.limits)))


@dataclass(frozen=True)
class LedgerEntry:
    sequence: int
    kind: str
    account_id: str
    execution_id: str | None
    amounts: dict[str, int]
    detail: str | None = None

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 1:
            raise ValueError("sequence must be a positive integer")
        object.__setattr__(self, "amounts", MappingProxyType(_amounts(self.amounts)))

    def to_dict(self) -> dict[str, object]:
        return {
            "sequence": self.sequence,
            "kind": self.kind,
            "account_id": self.account_id,
            "execution_id": self.execution_id,
            "amounts": dict(self.amounts),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class BudgetPolicy:
    limits: dict[str, int]
    warning_percent: int = 80
    overrun: str = "allow"

    def __post_init__(self) -> None:
        object.__setattr__(self, "limits", MappingProxyType(_amounts(self.limits)))
        if type(self.warning_percent) is not int or not 0 <= self.warning_percent <= 100:
            raise ValueError("warning_percent must be between 0 and 100")
        if self.overrun not in {"allow", "reject"}:
            raise ValueError("overrun must be 'allow' or 'reject'")


class ReservationRejected(RuntimeError):
    def __init__(self, account_id: str, dimension: Dimension, requested: int, remaining: int):
        self.account_id, self.dimension = account_id, dimension
        self.requested, self.remaining = requested, remaining
        super().__init__(
            f"{account_id} budget exhausted for {dimension}: "
            f"requested {requested}, remaining {remaining}"
        )


class BudgetLedger:
    """Thread-safe ledger with atomic ancestor charging and immutable event ordering."""

    def __init__(
        self,
        accounts: tuple[Account, ...] | list[Account],
        *,
        entries: tuple[LedgerEntry, ...] | list[LedgerEntry] = (),
        policy: BudgetPolicy | None = None,
    ):
        self._lock = threading.RLock()
        self.accounts: dict[str, Account] = {}
        self.entries: list[LedgerEntry] = []
        for account in accounts:
            if account.account_id in self.accounts:
                raise ValueError(f"duplicate account {account.account_id!r}")
            self.accounts[account.account_id] = account
        for account in self.accounts.values():
            if account.parent_id is not None and account.parent_id not in self.accounts:
                raise ValueError(f"unknown parent account {account.parent_id!r}")
            self._ancestors(account.account_id)
        self.policy = policy
        self._state = {
            key: {"reserved": dict.fromkeys(DIMENSIONS, 0), "spent": dict.fromkeys(DIMENSIONS, 0)}
            for key in self.accounts
        }
        self._executions: dict[str, tuple[str, dict[str, int]]] = {}
        self._completed: dict[str, LedgerEntry] = {}
        self._rejected: list[dict[str, object]] = []
        for entry in entries:
            self._apply(entry)
            self.entries.append(entry)

    def _ancestors(self, account_id: str) -> list[str]:
        chain, current = [], account_id
        while current is not None:
            if current in chain:
                raise ValueError("account hierarchy contains a cycle")
            chain.append(current)
            current = self.accounts[current].parent_id
        return chain

    def _append(
        self,
        kind: str,
        account_id: str,
        execution_id: str | None,
        values: dict[str, int],
        detail: str | None = None,
    ) -> LedgerEntry:
        entry = LedgerEntry(len(self.entries) + 1, kind, account_id, execution_id, values, detail)
        self._apply(entry)
        self.entries.append(entry)
        return entry

    def _check_capacity(self, account_id: str, amounts: dict[str, int]) -> None:
        for owner in self._ancestors(account_id):
            for dim in DIMENSIONS:
                used = self._state[owner]["reserved"][dim] + self._state[owner]["spent"][dim]
                available = self.accounts[owner].limits[dim] - used
                if amounts[dim] > available:
                    raise ReservationRejected(owner, dim, amounts[dim], max(0, available))

    def _apply(self, entry: LedgerEntry) -> None:
        if entry.sequence != len(self.entries) + 1 or entry.account_id not in self.accounts:
            raise ValueError("invalid ledger sequence or account")
        amount = _amounts(entry.amounts)
        if entry.kind == "rejected":
            self._rejected.append(
                {
                    "account_id": entry.account_id,
                    "execution_id": entry.execution_id,
                    "amounts": amount,
                    "detail": entry.detail,
                }
            )
        elif entry.kind == "reserve":
            if (
                not entry.execution_id
                or entry.execution_id in self._executions
                or entry.execution_id in self._completed
            ):
                raise ValueError("reservation requires a unique execution_id")
            self._check_capacity(entry.account_id, amount)
            for owner in self._ancestors(entry.account_id):
                for dim in DIMENSIONS:
                    self._state[owner]["reserved"][dim] += amount[dim]
            self._executions[entry.execution_id] = (entry.account_id, amount)
        elif entry.kind == "adjust" or entry.kind == "charge":
            try:
                self._check_capacity(entry.account_id, amount)
            except ReservationRejected:
                if entry.kind != "charge" or entry.detail != "overrun:allow":
                    raise
            for owner in self._ancestors(entry.account_id):
                for dim in DIMENSIONS:
                    self._state[owner]["spent"][dim] += amount[dim]
        elif entry.kind in {"settle", "release"}:
            if entry.execution_id not in self._executions:
                raise ValueError("entry references unknown execution")
            account, reserved = self._executions[entry.execution_id]
            if entry.account_id != account:
                raise ValueError("execution account mismatch")
            delta = {dim: max(0, amount[dim] - reserved[dim]) for dim in DIMENSIONS}
            if any(delta.values()):
                try:
                    self._check_capacity(account, delta)
                except ReservationRejected as error:
                    raise ValueError("replayed settlement exceeds account limit") from error
            for owner in self._ancestors(account):
                for dim in DIMENSIONS:
                    self._state[owner]["reserved"][dim] -= reserved[dim]
                    self._state[owner]["spent"][dim] += amount[dim]
            del self._executions[entry.execution_id]
            self._completed[entry.execution_id] = entry
        else:
            raise ValueError(f"unknown ledger entry kind {entry.kind!r}")

    def reserve(self, account_id: str, execution_id: str, estimates: dict[str, int]) -> LedgerEntry:
        values = _amounts(estimates)
        if not execution_id:
            raise ValueError("execution_id must be non-empty")
        with self._lock:
            if account_id not in self.accounts:
                raise ValueError(f"unknown account {account_id!r}")
            if execution_id in self._executions:
                if self._executions[execution_id] == (account_id, values):
                    return next(
                        e
                        for e in self.entries
                        if e.kind == "reserve" and e.execution_id == execution_id
                    )
                raise ValueError(
                    "execution_id already reserved with different attribution or estimate"
                )
            if execution_id in self._completed:
                raise ValueError("execution_id has already completed")
            try:
                self._check_capacity(account_id, values)
            except ReservationRejected as error:
                detail = f"{error.account_id}:{error.dimension}:{error.remaining}"
                self._append("rejected", account_id, execution_id, values, detail)
                raise
            return self._append("reserve", account_id, execution_id, values)

    def settle(self, execution_id: str, actual: dict[str, int]) -> LedgerEntry:
        values = _amounts(actual)
        with self._lock:
            if execution_id in self._completed:
                previous = self._completed[execution_id]
                if previous.kind == "settle" and dict(previous.amounts) == values:
                    return previous
                raise ValueError("execution_id already completed with different settlement")
            if execution_id not in self._executions:
                raise ValueError("unknown or already completed execution")
            account, reserved = self._executions[execution_id]
            extra = {dim: max(0, values[dim] - reserved[dim]) for dim in DIMENSIONS}
            try:
                self._check_capacity(account, extra)
            except ReservationRejected:
                if not self.policy or self.policy.overrun == "reject":
                    raise
            over = [dim for dim in DIMENSIONS if values[dim] > reserved[dim]]
            detail = "estimate_exceeded:" + ",".join(over) if over else None
            return self._append("settle", account, execution_id, values, detail)

    def release(self, execution_id: str) -> LedgerEntry:
        with self._lock:
            if execution_id not in self._executions:
                raise ValueError("unknown or already completed execution")
            account, _ = self._executions[execution_id]
            return self._append("release", account, execution_id, {})

    def charge(
        self,
        account_id: str,
        charge_id: str,
        amounts: dict[str, int],
        *,
        overrun: str | None = None,
    ) -> LedgerEntry:
        values = _amounts(amounts)
        if not charge_id:
            raise ValueError("charge_id must be non-empty")
        with self._lock:
            if account_id not in self.accounts:
                raise ValueError(f"unknown account {account_id!r}")
            if any(
                entry.kind == "charge" and entry.execution_id == charge_id for entry in self.entries
            ):
                prior = next(
                    e for e in self.entries if e.kind == "charge" and e.execution_id == charge_id
                )
                if prior.account_id == account_id and dict(prior.amounts) == values:
                    return prior
                raise ValueError("charge_id already used with different charge")
            try:
                self._check_capacity(account_id, values)
            except ReservationRejected as error:
                mode = overrun or (self.policy.overrun if self.policy else "reject")
                if mode == "reject":
                    self._append(
                        "rejected",
                        account_id,
                        charge_id,
                        values,
                        f"{error.account_id}:{error.dimension}:{error.remaining}",
                    )
                    raise
                if mode != "allow":
                    raise ValueError("overrun must be 'allow' or 'reject'") from error
                return self._append("charge", account_id, charge_id, values, "overrun:allow")
            return self._append("charge", account_id, charge_id, values)

    def adjust(
        self, account_id: str, execution_id: str, delta: dict[str, int], reason: str
    ) -> LedgerEntry:
        if not reason:
            raise ValueError("adjustment reason must be non-empty")
        values = _amounts(delta)
        with self._lock:
            if account_id not in self.accounts:
                raise ValueError(f"unknown account {account_id!r}")
            self._check_capacity(account_id, values)
            return self._append("adjust", account_id, execution_id, values, reason)

    def summary(self) -> dict[str, object]:
        with self._lock:
            attribution = {}
            for key, account in sorted(self.accounts.items()):
                state = self._state[key]
                used = {d: state["reserved"][d] + state["spent"][d] for d in DIMENSIONS}
                warnings = [
                    d
                    for d in DIMENSIONS
                    if account.limits[d]
                    and used[d] * 100
                    >= account.limits[d] * (self.policy.warning_percent if self.policy else 80)
                ]
                attribution[key] = {
                    "parent_id": account.parent_id,
                    "limits": dict(account.limits),
                    "reserved": dict(state["reserved"]),
                    "spent": dict(state["spent"]),
                    "remaining": {d: account.limits[d] - used[d] for d in DIMENSIONS},
                    "warnings": warnings,
                }
            roots = [key for key, account in self.accounts.items() if account.parent_id is None]
            run_totals = {
                field: {
                    dim: sum(self._state[key][field][dim] for key in roots) for dim in DIMENSIONS
                }
                for field in ("reserved", "spent")
            }
            return {
                "attribution": attribution,
                "run": run_totals,
                "active_reservations": {
                    k: {"account_id": v[0], "amounts": dict(v[1])}
                    for k, v in sorted(self._executions.items())
                },
                "rejected_reservations": list(self._rejected),
                "entries": [entry.to_dict() for entry in self.entries],
            }

    @classmethod
    def replay(
        cls,
        accounts: tuple[Account, ...] | list[Account],
        entries: tuple[LedgerEntry, ...] | list[LedgerEntry],
        *,
        policy: BudgetPolicy | None = None,
    ) -> BudgetLedger:
        return cls(accounts, entries=entries, policy=policy)

    @classmethod
    def read_jsonl(
        cls,
        accounts: tuple[Account, ...] | list[Account],
        path: str | Path,
        *,
        policy: BudgetPolicy | None = None,
    ) -> BudgetLedger:
        entries = [
            LedgerEntry(**json.loads(line))
            for line in Path(path).read_text(encoding="utf-8").splitlines()
            if line
        ]
        return cls.replay(accounts, entries, policy=policy)

    def write_jsonl(self, path: str | Path) -> None:
        with self._lock, Path(path).open("w", encoding="utf-8") as stream:
            for entry in self.entries:
                stream.write(
                    json.dumps(entry.to_dict(), sort_keys=True, separators=(",", ":")) + "\n"
                )
