"""Seeded workload generation and deterministic policy comparison."""

from __future__ import annotations

import heapq
import json
import random

from .core import AdmissionConfig, FairAdmissionScheduler, TenantPolicy


def seeded_workload(seed: int, runs_per_tenant: int = 100) -> list[str]:
    """Build a heterogeneous, reproducible JSONL workload."""
    if type(runs_per_tenant) is not int or runs_per_tenant <= 0:
        raise ValueError("runs_per_tenant must be a positive integer")
    rng = random.Random(seed)
    tenants = (("alpha", 2.0), ("beta", 1.0), ("gamma", 0.5))
    events: list[dict[str, object]] = []
    for index in range(runs_per_tenant):
        for tenant, _ in tenants:
            run_id = f"{tenant}-{index:05d}"
            arrival = index * 0.1 + rng.random() * 0.05
            cost = (0.25, 0.5, 1.0, 2.0)[rng.randrange(4)]
            events.append({"type": "arrival", "run_id": run_id, "tenant": tenant,
                           "time": round(arrival, 6), "cost": cost})
    arrivals = events
    events.sort(key=lambda event: (float(event["time"]), str(event["run_id"])))
    return [json.dumps(event, sort_keys=True, separators=(",", ":")) for event in arrivals]


def compare_workload(lines: list[str], capacity: int = 4) -> dict[str, object]:
    """Replay the same workload under equal-share and weighted policies."""
    tenant_weights = {"alpha": 2.0, "beta": 1.0, "gamma": 0.5}
    reports: dict[str, object] = {}
    for name, weighted in (("equal", False), ("weighted", True)):
        policies = {tenant: TenantPolicy(weight if weighted else 1.0, capacity)
                    for tenant, weight in tenant_weights.items()}
        scheduler = FairAdmissionScheduler(AdmissionConfig(capacity, policies))
        arrivals = [json.loads(line) for line in lines]
        horizon = max((float(event["time"]) for event in arrivals), default=0.0)
        completions: list[tuple[float, str]] = []
        scheduled: set[str] = set()
        cursor = 0
        while cursor < len(arrivals) or (completions and completions[0][0] <= horizon):
            arrival_time = (
                float(arrivals[cursor]["time"]) if cursor < len(arrivals) else float("inf")
            )
            finish_time = completions[0][0] if completions else float("inf")
            if finish_time <= arrival_time:
                finish, run_id = heapq.heappop(completions)
                scheduler.complete(run_id, finish)
            else:
                arrival = arrivals[cursor]
                scheduler.submit(str(arrival["run_id"]), str(arrival["tenant"]), arrival_time,
                                 float(arrival.get("cost", 1.0)))
                cursor += 1
            for run_id, record in sorted(scheduler.running.items()):
                if run_id not in scheduled:
                    heapq.heappush(completions, (scheduler.clock + float(record["cost"]), run_id))
                    scheduled.add(run_id)
        reports[name] = scheduler.result()
    return {"reports": reports}
