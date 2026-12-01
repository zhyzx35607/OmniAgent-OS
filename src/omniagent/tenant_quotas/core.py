"""Durable, tenant-isolated reservations with idempotent fenced usage reports."""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any


@dataclass(frozen=True)
class QuotaPolicy:
    limit: int
    version: int = 1

    def __post_init__(self) -> None:
        if type(self.limit) is not int or self.limit < 0:
            raise ValueError("limit must be a non-negative integer")
        if type(self.version) is not int or self.version < 1:
            raise ValueError("version must be a positive integer")


@dataclass(frozen=True)
class Admission:
    admitted: bool
    tenant_id: str
    run_id: str
    fence: int | None
    reason: str | None = None


def _identifier(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


class QuotaLedger:
    """Append-only JSONL ledger. Each mutation reloads under a process lock."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._state = self._replay()

    def _replay(self) -> dict[str, Any]:
        state: dict[str, Any] = {"sequence": 0, "policies": {}, "runs": {},
                                 "idempotency": {}, "usage": {}}
        if not self.path.exists():
            return state
        with self.path.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, 1):
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict) or set(event) != {"sequence", "kind", "data"}:
                        raise ValueError("invalid event fields")
                    if event["sequence"] != state["sequence"] + 1:
                        raise ValueError("non-contiguous sequence")
                    _apply(state, event)
                except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
                    raise ValueError(f"invalid quota event at line {number}") from error
        return state

    def _append(self, kind: str, data: dict[str, Any]) -> None:
        with self.path.open("a+", encoding="utf-8") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            self._state = self._replay()
            event = {"sequence": self._state["sequence"] + 1, "kind": kind, "data": data}
            encoded = json.dumps(
                event, sort_keys=True, separators=(",", ":"), allow_nan=False
            ) + "\n"
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
            _apply(self._state, event)
            fcntl.flock(stream, fcntl.LOCK_UN)

    def _exclusive_state(self) -> tuple[Any, dict[str, Any]]:
        stream = self.path.open("a+", encoding="utf-8")
        fcntl.flock(stream, fcntl.LOCK_EX)
        return stream, self._replay()

    @staticmethod
    def _unlock(stream: Any) -> None:
        fcntl.flock(stream, fcntl.LOCK_UN)
        stream.close()

    @property
    def state(self) -> dict[str, Any]:
        with self._lock:
            self._state = self._replay()
            return json.loads(json.dumps(self._state))

    def set_policy(self, tenant_id: str, policy: QuotaPolicy) -> None:
        _identifier(tenant_id, "tenant_id")
        if not isinstance(policy, QuotaPolicy):
            raise TypeError("policy must be QuotaPolicy")
        with self._lock:
            stream, state = self._exclusive_state()
            try:
                current = state["policies"].get(tenant_id)
                if current and policy.version <= current["version"]:
                    raise ValueError("policy version must increase")
                self._append_locked(stream, state, "policy.set", {
                    "tenant_id": tenant_id, "limit": policy.limit, "version": policy.version})
            finally:
                self._unlock(stream)

    def reserve(self, tenant_id: str, run_id: str, amount: int, idempotency_key: str) -> Admission:
        _identifier(tenant_id, "tenant_id")
        _identifier(run_id, "run_id")
        _identifier(idempotency_key, "idempotency_key")
        if type(amount) is not int or amount < 0:
            raise ValueError("amount must be a non-negative integer")
        with self._lock:
            stream, state = self._exclusive_state()
            try:
                return self._reserve_locked(stream, state, tenant_id, run_id, amount,
                                            idempotency_key)
            finally:
                self._unlock(stream)

    def _reserve_locked(self, stream: Any, state: dict[str, Any], tenant_id: str,
                        run_id: str, amount: int, idempotency_key: str) -> Admission:
        run_key = _run_key(tenant_id, run_id)
        idem_key = _idem_key(tenant_id, idempotency_key)
        prior = state["idempotency"].get(idem_key)
        if prior:
            if prior["run_id"] != run_id or prior["amount"] != amount or prior["kind"] != "reserve":
                raise ValueError("idempotency key reused with different operation")
            run = state["runs"][run_key]
            return Admission(run["status"] == "reserved", tenant_id, run_id,
                             run["fence"], None if run["status"] == "reserved" else "closed")
        run = state["runs"].get(run_key)
        if run and run["status"] == "reserved":
            if run["amount"] != amount:
                raise ValueError("run already reserved with a different amount")
            return Admission(True, tenant_id, run_id, run["fence"])
        policy = state["policies"].get(tenant_id)
        if policy is None:
            raise ValueError("tenant has no quota policy")
        usage = state["usage"].get(tenant_id, 0)
        pending = sum(item["amount"] for item in state["runs"].values()
                      if item["tenant_id"] == tenant_id and item["status"] == "reserved")
        if amount > policy["limit"] - usage - pending:
            return Admission(False, tenant_id, run_id, None, "quota_exceeded")
        fence = (run["fence"] + 1) if run else 1
        self._append_locked(stream, state, "run.reserved", {
            "tenant_id": tenant_id, "run_id": run_id, "amount": amount, "fence": fence,
            "idempotency_key": idempotency_key, "policy_version": policy["version"]})
        return Admission(True, tenant_id, run_id, fence)

    def _append_locked(self, stream: Any, state: dict[str, Any], kind: str,
                       data: dict[str, Any]) -> None:
        self._state = state
        event = {"sequence": state["sequence"] + 1, "kind": kind, "data": data}
        stream.seek(0, os.SEEK_END)
        stream.write(json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)
                     + "\n")
        stream.flush()
        os.fsync(stream.fileno())
        _apply(state, event)

    def commit(self, tenant_id: str, run_id: str, fence: int, actual: int,
               idempotency_key: str) -> bool:
        _identifier(tenant_id, "tenant_id")
        _identifier(run_id, "run_id")
        _identifier(idempotency_key, "idempotency_key")
        if type(fence) is not int or fence < 1 or type(actual) is not int or actual < 0:
            raise ValueError("fence and actual usage must be non-negative integers")
        with self._lock:
            stream, state = self._exclusive_state()
            try:
                idem_key = _idem_key(tenant_id, idempotency_key)
                prior = state["idempotency"].get(idem_key)
                if prior:
                    return prior == {"run_id": run_id, "amount": actual, "kind": "commit"}
                key = _run_key(tenant_id, run_id)
                run = state["runs"].get(key)
                if (not run or run["status"] != "reserved" or run["fence"] != fence or
                        actual > run["amount"]):
                    return False
                self._append_locked(stream, state, "run.committed", {
                    "tenant_id": tenant_id, "run_id": run_id, "fence": fence,
                    "actual": actual, "idempotency_key": idempotency_key})
                return True
            finally:
                self._unlock(stream)

    def release(self, tenant_id: str, run_id: str, fence: int, idempotency_key: str) -> bool:
        _identifier(tenant_id, "tenant_id")
        _identifier(run_id, "run_id")
        _identifier(idempotency_key, "idempotency_key")
        with self._lock:
            stream, state = self._exclusive_state()
            try:
                idem_key = _idem_key(tenant_id, idempotency_key)
                prior = state["idempotency"].get(idem_key)
                if prior:
                    return prior == {"run_id": run_id, "amount": 0, "kind": "release"}
                run = state["runs"].get(_run_key(tenant_id, run_id))
                if not run or run["status"] != "reserved" or run["fence"] != fence:
                    return False
                self._append_locked(stream, state, "run.released", {
                    "tenant_id": tenant_id, "run_id": run_id, "fence": fence,
                    "idempotency_key": idempotency_key})
                return True
            finally:
                self._unlock(stream)

    def reconcile(self, tenant_id: str, run_id: str, fence: int, actual: int,
                  idempotency_key: str) -> bool:
        """Apply a final worker report through the same fenced, bounded commit path."""
        return self.commit(tenant_id, run_id, fence, actual, idempotency_key)

    def summary(self) -> dict[str, dict[str, int]]:
        state = self.state
        tenants = set(state["policies"]) | {item["tenant_id"] for item in state["runs"].values()}
        return {tenant: {"committed": state["usage"].get(tenant, 0),
                         "reserved": sum(
                             run["amount"] for run in state["runs"].values()
                             if run["tenant_id"] == tenant and run["status"] == "reserved"
                         ),
                         "limit": state["policies"].get(tenant, {}).get("limit", 0)}
                for tenant in sorted(tenants)}


def _run_key(tenant_id: str, run_id: str) -> str:
    return json.dumps([tenant_id, run_id], separators=(",", ":"))


def _idem_key(tenant_id: str, key: str) -> str:
    return json.dumps([tenant_id, key], separators=(",", ":"))


def _apply(state: dict[str, Any], event: dict[str, Any]) -> None:
    kind, data = event["kind"], event["data"]
    if event.get("sequence") != state["sequence"] + 1 or not isinstance(data, dict):
        raise ValueError("invalid event sequence or payload")
    tenant, run_id = data.get("tenant_id"), data.get("run_id")
    if kind == "policy.set":
        current = state["policies"].get(tenant)
        if current and data["version"] <= current["version"]:
            raise ValueError("policy version did not advance")
        state["policies"][tenant] = {"limit": data["limit"], "version": data["version"]}
    elif kind == "run.reserved":
        key = _run_key(tenant, run_id)
        prior = state["runs"].get(key)
        expected = prior["fence"] + 1 if prior else 1
        if data["fence"] != expected or tenant not in state["policies"]:
            raise ValueError("invalid reservation fence or policy")
        policy = state["policies"][tenant]
        pending = sum(item["amount"] for item in state["runs"].values()
                      if item["tenant_id"] == tenant and item["status"] == "reserved")
        if (data["policy_version"] != policy["version"] or
                data["amount"] > policy["limit"] - state["usage"].get(tenant, 0) - pending):
            raise ValueError("reservation exceeds current policy")
        if prior and prior["status"] == "reserved":
            raise ValueError("run already reserved")
        state["runs"][key] = {"tenant_id": tenant, "run_id": run_id,
                              "amount": data["amount"], "fence": data["fence"],
                              "status": "reserved"}
        state["idempotency"][_idem_key(tenant, data["idempotency_key"])] = {
            "run_id": run_id, "amount": data["amount"], "kind": "reserve"}
    elif kind in ("run.committed", "run.released"):
        key = _run_key(tenant, run_id)
        run = state["runs"].get(key)
        if not run or run["status"] != "reserved" or data["fence"] != run["fence"]:
            raise ValueError("stale or unknown run report")
        commit = kind == "run.committed"
        actual = data["actual"] if commit else 0
        if type(actual) is not int or actual < 0 or actual > run["amount"]:
            raise ValueError("reported usage exceeds reservation")
        run.update(status="committed" if commit else "released", actual=actual)
        state["usage"][tenant] = state["usage"].get(tenant, 0) + actual
        state["idempotency"][_idem_key(tenant, data["idempotency_key"])] = {
            "run_id": run_id, "amount": actual, "kind": "commit" if commit else "release"}
    else:
        raise ValueError("unknown quota event")
    state["sequence"] = event["sequence"]


def replay_jsonl(path: str | Path) -> dict[str, Any]:
    """Replay one JSONL event stream into stable per-tenant totals."""
    ledger = QuotaLedger(path)
    return {"sequence": ledger.state["sequence"], "tenants": ledger.summary()}
