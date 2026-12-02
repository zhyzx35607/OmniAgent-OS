"""Deterministic weighted admission control for shared run capacity."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class TenantPolicy:
    weight: float = 1.0
    max_concurrent: int = 1
    capabilities: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if isinstance(self.weight, bool) or not math.isfinite(self.weight) or self.weight <= 0:
            raise ValueError("tenant weight must be finite and positive")
        if type(self.max_concurrent) is not int or self.max_concurrent <= 0:
            raise ValueError("tenant max_concurrent must be a positive integer")
        if not isinstance(self.capabilities, (set, frozenset)) or any(
            not isinstance(item, str) or not item for item in self.capabilities
        ):
            raise ValueError("capabilities must be a set of non-empty strings")


@dataclass(frozen=True)
class RunRequest:
    run_id: str
    tenant: str
    arrival_time: float
    resource_estimate: float = 1.0
    capabilities: frozenset[str] = frozenset()
    budget: float = math.inf

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id:
            raise ValueError("run_id must be a non-empty string")
        if not isinstance(self.tenant, str) or not self.tenant:
            raise ValueError("tenant must be a non-empty string")
        if (isinstance(self.arrival_time, bool) or not math.isfinite(self.arrival_time)
                or self.arrival_time < 0):
            raise ValueError("arrival_time must be finite and non-negative")
        if (isinstance(self.resource_estimate, bool) or not math.isfinite(self.resource_estimate)
                or self.resource_estimate <= 0):
            raise ValueError("resource_estimate must be finite and positive")
        if isinstance(self.budget, bool) or self.budget <= 0 or math.isnan(self.budget):
            raise ValueError("budget must be positive")
        if not isinstance(self.capabilities, (set, frozenset)) or any(
            not isinstance(item, str) or not item for item in self.capabilities
        ):
            raise ValueError("capabilities must be a set of non-empty strings")


@dataclass(frozen=True)
class AdmissionConfig:
    capacity: int
    tenants: dict[str, TenantPolicy] = field(default_factory=dict)
    aging_interval: float = 1.0
    aging_boost: float = 0.1
    max_events: int = 100_000
    max_line_bytes: int = 1_048_576
    max_queue: int = 10_000

    def __post_init__(self) -> None:
        if type(self.capacity) is not int or self.capacity <= 0:
            raise ValueError("capacity must be a positive integer")
        if not math.isfinite(self.aging_interval) or self.aging_interval <= 0:
            raise ValueError("aging_interval must be finite and positive")
        if not math.isfinite(self.aging_boost) or self.aging_boost < 0:
            raise ValueError("aging_boost must be finite and non-negative")
        if type(self.max_events) is not int or self.max_events <= 0:
            raise ValueError("max_events must be positive")
        if type(self.max_line_bytes) is not int or self.max_line_bytes <= 0:
            raise ValueError("max_line_bytes must be positive")
        if type(self.max_queue) is not int or self.max_queue < 0:
            raise ValueError("max_queue must be a non-negative integer")
        if any(not name or not isinstance(name, str) for name in self.tenants):
            raise ValueError("tenant names must be non-empty strings")

    def tenant(self, name: str) -> TenantPolicy:
        return self.tenants.get(name, TenantPolicy())


class FairAdmissionScheduler:
    """Weighted virtual-finish ordering with bounded wait-based priority aging."""

    def __init__(self, config: AdmissionConfig) -> None:
        self.config = config
        self.waiting: dict[str, dict[str, Any]] = {}
        self.running: dict[str, dict[str, Any]] = {}
        self.completed: dict[str, dict[str, Any]] = {}
        self.cancelled: set[str] = set()
        self.virtual_time = 0.0
        self.tenant_finish: dict[str, float] = {}
        self.tenant_last_admitted: dict[str, float] = {}
        self.decisions: list[dict[str, Any]] = []
        self.clock = 0.0
        self._sequence = 0
        self._waiting_since: dict[str, float] = {}

    def _emit(self, kind: str, run_id: str, reason: str, **details: Any) -> dict[str, Any]:
        decision = {"sequence": len(self.decisions), "time": self.clock, "type": kind,
                    "run_id": run_id, "reason": reason, **details}
        self.decisions.append(decision)
        return decision

    def submit(
        self, run_id: str, tenant: str, now: float, cost: float = 1.0,
        capabilities: frozenset[str] | set[str] = frozenset(), budget: float = math.inf,
    ) -> list[dict[str, Any]]:
        self._time(now)
        if not isinstance(run_id, str) or not run_id or not isinstance(tenant, str) or not tenant:
            raise ValueError("run_id and tenant must be non-empty strings")
        if isinstance(cost, bool) or not math.isfinite(cost) or cost <= 0:
            raise ValueError("cost must be finite and positive")
        if isinstance(budget, bool) or budget <= 0 or math.isnan(budget):
            raise ValueError("budget must be positive")
        if not isinstance(capabilities, (set, frozenset)) or any(
            not isinstance(item, str) or not item for item in capabilities
        ):
            raise ValueError("capabilities must be a set of non-empty strings")
        if (run_id in self.waiting or run_id in self.running or run_id in self.completed
                or run_id in self.cancelled):
            return [self._emit("rejection", run_id, "duplicate_run")]
        policy = self.config.tenant(tenant)
        if cost > budget:
            return [self._emit("rejection", run_id, "budget_exceeded", tenant=tenant)]
        if not frozenset(capabilities) <= policy.capabilities:
            return [self._emit("rejection", run_id, "unsupported_capability", tenant=tenant)]
        if len(self.waiting) >= self.config.max_queue and len(self.running) >= self.config.capacity:
            return [self._emit("rejection", run_id, "queue_full", tenant=tenant)]
        self.waiting[run_id] = {"run_id": run_id, "tenant": tenant, "arrival": now,
                                "cost": float(cost), "sequence": self._sequence,
                                "capabilities": frozenset(capabilities), "budget": budget}
        self._waiting_since[run_id] = now
        self._sequence += 1
        return [self._emit("defer", run_id, "queued", tenant=tenant)] + self._drain()

    def submit_run(self, run: RunRequest) -> list[dict[str, Any]]:
        return self.submit(run.run_id, run.tenant, run.arrival_time,
                           run.resource_estimate, run.capabilities, run.budget)

    def complete(self, run_id: str, now: float) -> list[dict[str, Any]]:
        self._time(now)
        if run_id not in self.running:
            return [self._emit("rejection", run_id, "not_running")]
        record = self.running.pop(run_id)
        record["finish"] = now
        self.completed[run_id] = record
        decisions = [self._emit("release", run_id, "completed", tenant=record["tenant"])]
        return decisions + self._drain()

    def cancel(self, run_id: str, now: float) -> list[dict[str, Any]]:
        self._time(now)
        if run_id in self.waiting:
            record = self.waiting.pop(run_id)
            self._waiting_since.pop(run_id, None)
            self.cancelled.add(run_id)
            decisions = [self._emit("cancellation", run_id, "cancelled_while_waiting",
                                    tenant=record["tenant"])]
            return decisions + self._drain()
        if run_id in self.running:
            record = self.running.pop(run_id)
            record["finish"] = now
            self.cancelled.add(run_id)
            decisions = [self._emit("release", run_id, "cancelled", tenant=record["tenant"])]
            return decisions + self._drain()
        return [self._emit("rejection", run_id, "not_active")]

    def _time(self, now: float) -> None:
        if isinstance(now, bool) or not math.isfinite(now) or now < self.clock:
            raise ValueError("event time must be finite and monotonic")
        self.clock = now

    def _score(self, record: dict[str, Any]) -> tuple[float, float, int, str]:
        tenant = record["tenant"]
        policy = self.config.tenant(tenant)
        finish = self.tenant_finish.get(tenant, self.virtual_time)
        finish += record["cost"] / policy.weight
        age = math.floor(
            (self.clock - self._waiting_since[record["run_id"]]) / self.config.aging_interval
        )
        # A single bounded boost improves aged requests without replacing the
        # weighted virtual-finish order with FIFO under sustained backlog.
        effective = finish - min(age, 1) * self.config.aging_boost
        return (
            effective,
            record["arrival"],
            record["sequence"],
            record["run_id"],
        )

    def _drain(self) -> list[dict[str, Any]]:
        decisions: list[dict[str, Any]] = []
        while self.waiting and len(self.running) < self.config.capacity:
            active_by_tenant: dict[str, int] = {}
            for record in self.running.values():
                tenant = record["tenant"]
                active_by_tenant[tenant] = active_by_tenant.get(tenant, 0) + 1
            eligible = [record for record in self.waiting.values()
                        if active_by_tenant.get(record["tenant"], 0) <
                        self.config.tenant(record["tenant"]).max_concurrent
                        ]
            if not eligible:
                break
            record = min(eligible, key=self._score)
            del self.waiting[record["run_id"]]
            self._waiting_since.pop(record["run_id"], None)
            policy = self.config.tenant(record["tenant"])
            virtual_finish = max(
                self.tenant_finish.get(record["tenant"], 0.0), self.virtual_time
            ) + record["cost"] / policy.weight
            self.tenant_finish[record["tenant"]] = virtual_finish
            self.tenant_last_admitted[record["tenant"]] = self.clock
            self.virtual_time = min(
                (self.tenant_finish.get(name, self.virtual_time) for name in self.config.tenants),
                default=virtual_finish,
            )
            self.running[record["run_id"]] = {**record, "start": self.clock}
            decisions.append(self._emit("admission", record["run_id"], "capacity_available",
                                        tenant=record["tenant"], weight=policy.weight,
                                        active=len(self.running), capacity=self.config.capacity))
        return decisions

    def result(self) -> dict[str, Any]:
        tenants = sorted(
            {r["tenant"] for r in self.completed.values()}
            | {r["tenant"] for r in self.running.values()}
            | {r["tenant"] for r in self.waiting.values()}
            | {d["tenant"] for d in self.decisions if d.get("type") == "rejection"
               and "tenant" in d}
        )
        service = {tenant: sum(r["cost"] for r in self.completed.values()
                               if r["tenant"] == tenant) for tenant in tenants}
        total = sum(service.values())
        per_tenant = {}
        observed = self.completed | self.running | self.waiting
        for tenant in tenants:
            admitted = sum(r["tenant"] == tenant for r in self.completed.values())
            admitted += sum(r["tenant"] == tenant for r in self.running.values())
            per_tenant[tenant] = {
                "service": service[tenant],
                "service_share": service[tenant] / total if total else 0.0,
                "admitted": admitted,
                "waiting": sum(r["tenant"] == tenant for r in self.waiting.values()),
                "rejected": sum(d["type"] == "rejection" and d.get("tenant") == tenant
                                for d in self.decisions),
                "mean_wait": (
                    sum(r.get("start", 0) - r["arrival"] for r in self.completed.values()
                        if r["tenant"] == tenant) / max(1, admitted) if admitted else 0.0
                ),
                "max_wait": max(
                    (r.get("start", self.clock) - r["arrival"]
                     for r in observed.values()
                     if r["tenant"] == tenant), default=0.0
                ),
                "starvation_events": sum(
                    r.get("start", self.clock) - r["arrival"] >= self.config.aging_interval
                    for r in observed.values()
                    if r["tenant"] == tenant
                ),
            }
        timeline = []
        for run_id, record in sorted((self.completed | self.running).items()):
            timeline.append({
                "run_id": run_id,
                "tenant": record["tenant"],
                "start": record["start"],
                "finish": record.get("finish"),
                "status": "running" if run_id in self.running else "completed",
            })
        return {
            "decisions": self.decisions,
            "timeline": timeline,
            "metrics": {
                "per_tenant": per_tenant,
                "global_capacity": self.config.capacity,
                "peak_concurrency": max(
                    (d["active"] for d in self.decisions if d["type"] == "admission"), default=0
                ),
            },
        }


def replay_lines(lines: list[str], config: AdmissionConfig) -> dict[str, Any]:
    if len(lines) > config.max_events:
        raise ValueError("event limit exceeded")
    scheduler = FairAdmissionScheduler(config)
    for line_number, line in enumerate(lines, 1):
        if len(line.encode("utf-8")) > config.max_line_bytes:
            raise ValueError(f"line {line_number} exceeds size limit")
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise ValueError("event must be an object with a type")
            kind = event["type"]
            if kind == "arrival":
                scheduler.submit(
                    event["run_id"], event["tenant"], event["time"], event.get("cost", 1.0),
                    frozenset(event.get("capabilities", [])), event.get("budget", math.inf),
                )
            elif kind == "completion":
                scheduler.complete(event["run_id"], event["time"])
            elif kind == "cancellation":
                scheduler.cancel(event["run_id"], event["time"])
            else:
                raise ValueError(f"unknown event type: {kind}")
        except (KeyError, TypeError, json.JSONDecodeError) as error:
            raise ValueError(f"invalid event on line {line_number}") from error
    return scheduler.result()


def replay_file(path: str | Path, config: AdmissionConfig) -> dict[str, Any]:
    return replay_lines(Path(path).read_text(encoding="utf-8").splitlines(), config)


def canonical_json(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"
