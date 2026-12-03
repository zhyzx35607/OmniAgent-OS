"""JSONL scenario runner for deterministic worker admission.

Each non-empty input line is one independent scheduling trace with this shape::

    {"scenario_id":"contention", "now":100,
     "policy":{"capacity_ttl":30,"fairness":"fifo"},
     "workers":[{"worker_id":"w1", "total":{"cpu_millis":2000,
       "memory_mb":2048,"gpu_slots":0}, "available":{"cpu_millis":1000,
       "memory_mb":1024,"gpu_slots":0}, "capabilities":["llm"],
       "queue_depth":0,"queue_limit":2,"observed_at":95,
       "lease_expires_at":200}],
     "tasks":[{"task_id":"t1","tenant_id":"alpha",
       "resources":{"cpu_millis":1000,"memory_mb":512,"gpu_slots":0},
       "capabilities":["llm"],"priority":0,"enqueued_at":90}]}

The runner emits one canonical JSONL decision per task, followed by a summary
record. It executes every trace twice and checks that both the decisions and
capacity invariants match before returning output.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .controller import AdmissionController
from .models import (
    AdmissionPolicy,
    DecisionStatus,
    LeaseState,
    ResourceDelta,
    ResourceVector,
    TaskRequest,
    WorkerCapacity,
    WorkerState,
)


def _resource(raw: Mapping[str, Any], label: str) -> ResourceVector:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} must be a resource object")
    try:
        return ResourceVector(
            cpu_millis=raw["cpu_millis"],
            memory_mb=raw["memory_mb"],
            gpu_slots=raw.get("gpu_slots", 0),
        )
    except KeyError as exc:
        raise ValueError(f"{label} is missing {exc.args[0]}") from exc


def _build_policy(raw: Mapping[str, Any] | None) -> AdmissionPolicy:
    if raw is None:
        return AdmissionPolicy()
    if not isinstance(raw, Mapping):
        raise ValueError("policy must be an object")
    return AdmissionPolicy(**raw)


def _build_workers(raw_workers: Iterable[Mapping[str, Any]]) -> tuple[WorkerCapacity, ...]:
    workers: list[WorkerCapacity] = []
    for raw in raw_workers:
        if not isinstance(raw, Mapping):
            raise ValueError("each worker must be an object")
        workers.append(
            WorkerCapacity(
                worker_id=raw["worker_id"],
                total=_resource(raw["total"], "worker.total"),
                available=_resource(raw["available"], "worker.available"),
                capabilities=frozenset(raw.get("capabilities", ())),
                queue_depth=raw.get("queue_depth", 0),
                queue_limit=raw.get("queue_limit", 100),
                state=WorkerState(raw.get("state", WorkerState.ACTIVE.value)),
                lease_state=LeaseState(raw.get("lease_state", LeaseState.HELD.value)),
                observed_at=raw.get("observed_at", 0),
                lease_expires_at=raw.get("lease_expires_at"),
            )
        )
    return tuple(workers)


def _build_tasks(raw_tasks: Iterable[Mapping[str, Any]]) -> tuple[TaskRequest, ...]:
    tasks: list[TaskRequest] = []
    for raw in raw_tasks:
        if not isinstance(raw, Mapping):
            raise ValueError("each task must be an object")
        tasks.append(
            TaskRequest(
                task_id=raw["task_id"],
                tenant_id=raw["tenant_id"],
                resources=_resource(raw["resources"], "task.resources"),
                capabilities=frozenset(raw.get("capabilities", ())),
                priority=raw.get("priority", 0),
                enqueued_at=raw.get("enqueued_at", 0),
            )
        )
    return tuple(tasks)


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _run_once(scenario: Mapping[str, Any]) -> list[dict[str, Any]]:
    scenario_id = scenario.get("scenario_id", "scenario")
    if not isinstance(scenario_id, str) or not scenario_id:
        raise ValueError("scenario_id must be a non-empty string")
    now = scenario.get("now")
    policy = _build_policy(scenario.get("policy"))
    workers = _build_workers(scenario.get("workers", ()))
    tasks = _build_tasks(scenario.get("tasks", ()))

    controller = AdmissionController(workers, policy)
    decisions = controller.admit(tasks, now=now)
    decision_rows: list[dict[str, Any]] = []
    status_counts: Counter[str] = Counter()
    worker_growth = {worker.worker_id: 0 for worker in workers}
    consumed = {worker.worker_id: ResourceDelta() for worker in workers}
    decisions_have_explicit_causes = True
    assigned_workers_available = True
    non_admitted_accounting = True
    admitted_deltas_valid = True

    by_worker_id = {worker.worker_id: worker for worker in workers}
    for decision in decisions:
        row = {"type": "decision", "scenario_id": scenario_id, **decision.to_dict()}
        decision_rows.append(row)
        status = decision.status.value
        status_counts[status] += 1
        decisions_have_explicit_causes &= bool(decision.reason.value)
        if decision.status is not DecisionStatus.ADMITTED:
            non_admitted_accounting &= (
                decision.worker_id is None
                and decision.capacity_delta == ResourceDelta()
            )
        else:
            admitted_deltas_valid &= (
                decision.worker_id is not None
                and decision.capacity_delta.cpu_millis <= 0
                and decision.capacity_delta.memory_mb <= 0
                and decision.capacity_delta.gpu_slots <= 0
            )
        if decision.status is DecisionStatus.ADMITTED:
            worker = by_worker_id.get(decision.worker_id)
            if worker is None:
                assigned_workers_available = False
                continue
            worker_growth[worker.worker_id] += 1
            delta = decision.capacity_delta
            prior = consumed[worker.worker_id]
            consumed[worker.worker_id] = ResourceDelta(
                prior.cpu_millis + delta.cpu_millis,
                prior.memory_mb + delta.memory_mb,
                prior.gpu_slots + delta.gpu_slots,
            )
            assigned_workers_available &= (
                worker.state is WorkerState.ACTIVE
                and worker.lease_state is LeaseState.HELD
                and (worker.lease_expires_at is None or worker.lease_expires_at > now)
                and 0 <= now - worker.observed_at <= policy.capacity_ttl
            )

    capacities_after: dict[str, dict[str, int]] = {}
    accounting_valid = True
    capacity_valid = True
    queue_bounded = True
    for worker in workers:
        remaining = controller.remaining_capacity(worker.worker_id)
        capacities_after[worker.worker_id] = remaining.to_dict()
        expected = consumed[worker.worker_id].apply(worker.available)
        accounting_valid &= remaining == expected
        capacity_valid &= worker.total.fits(remaining)
        depth_after = worker.queue_depth + worker_growth[worker.worker_id]
        queue_bounded &= depth_after <= worker.queue_limit

    deferred_bounded = status_counts[DecisionStatus.DEFERRED.value] <= policy.max_pending
    invariants = {
        "all_tasks_have_decisions": len(decisions) == len(tasks),
        "capacity_accounting": accounting_valid,
        "capacity_nonnegative_and_within_total": capacity_valid,
        "queue_growth_bounded": queue_bounded,
        "deferred_queue_bounded": deferred_bounded,
        "decisions_have_explicit_causes": decisions_have_explicit_causes,
        "non_admitted_decisions_have_no_capacity_delta": non_admitted_accounting,
        "admitted_capacity_deltas_are_consumption": admitted_deltas_valid,
        "assignments_use_live_workers": assigned_workers_available,
    }
    summary = {
        "type": "summary",
        "scenario_id": scenario_id,
        "policy_id": policy.policy_id,
        "decision_count": len(decisions),
        "status_counts": {key: status_counts[key] for key in sorted(status_counts)},
        "queue_growth": {key: worker_growth[key] for key in sorted(worker_growth)},
        "queue_depth_after": {
            worker.worker_id: worker.queue_depth + worker_growth[worker.worker_id]
            for worker in sorted(workers, key=lambda item: item.worker_id)
        },
        "capacity_after": {
            key: capacities_after[key] for key in sorted(capacities_after)
        },
        "invariants": invariants,
    }
    if not all(invariants.values()):
        failed = ", ".join(name for name, passed in invariants.items() if not passed)
        raise AssertionError(f"scenario {scenario_id!r} violated invariants: {failed}")
    return [*decision_rows, summary]


def run_scenario(scenario: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run one trace twice and return decisions plus a verified summary."""
    first = _run_once(scenario)
    second = _run_once(scenario)
    if _canonical(first) != _canonical(second):
        scenario_id = scenario.get("scenario_id", "scenario")
        raise AssertionError(f"scenario {scenario_id!r} is not replayable")
    first[-1]["invariants"]["deterministic_replay"] = True
    return first


def run_jsonl(text: str, *, source: str = "<jsonl>") -> str:
    """Run JSONL scenario records and return canonical decision JSONL."""
    output: list[str] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            scenario = json.loads(line)
            if not isinstance(scenario, Mapping):
                raise ValueError("scenario record must be a JSON object")
            rows = run_scenario(scenario)
        except (KeyError, TypeError, ValueError, AssertionError) as exc:
            raise ValueError(f"{source}:{line_number}: {exc}") from exc
        output.extend(_canonical(row) for row in rows)
    return "\n".join(output) + ("\n" if output else "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", default="-", help="JSONL trace path or - for stdin")
    args = parser.parse_args(argv)
    try:
        if args.input == "-":
            source = "<stdin>"
            contents = sys.stdin.read()
        else:
            path = Path(args.input)
            source = str(path)
            contents = path.read_text(encoding="utf-8")
        sys.stdout.write(run_jsonl(contents, source=source))
    except (OSError, UnicodeError, ValueError, AssertionError) as exc:
        print(f"worker-admission scenario: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
