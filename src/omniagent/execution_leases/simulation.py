"""Deterministic multi-worker verification and simulation for fenced leases."""

from __future__ import annotations

import random
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omniagent.execution_leases.authority import Lease, LeaseAuthority
from omniagent.execution_leases.results import AdmissionStatus, ResultAdmission
from omniagent.execution_leases.worker import (
    LeaseContext,
    ResultAdmissionBridge,
    WorkerLeaseAdapter,
)


@dataclass
class SimulatedClock:
    now: float = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance_to(self, instant: float) -> None:
        if instant < self.now:
            raise ValueError("simulated time cannot move backwards")
        self.now = instant

    def advance(self, seconds: float) -> None:
        self.advance_to(self.now + seconds)


class _SimulationTransport:
    def __init__(self, authority: LeaseAuthority, admission: ResultAdmission):
        self.authority = authority
        self.result_bridge = ResultAdmissionBridge(admission)

    def heartbeat(self, request: Any) -> Lease | None:
        lease = request.lease
        return self.authority.renew(
            lease.task_id,
            lease.attempt_id,
            lease.worker_id,
            lease.fencing_epoch,
            request.ttl_seconds,
        )

    def publish_result(self, request: Any) -> Any:
        return self.result_bridge.publish_result(request)


def verify_schedules(seed: int = 7319, schedules: int = 500) -> dict[str, int]:
    """Exercise randomized deterministic transition schedules against SQLite."""
    if schedules < 1:
        raise ValueError("schedules must be positive")
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory(prefix=".execution-leases-verify-", dir=Path.cwd()) as temp:
        database_path = Path(temp) / "authority.sqlite"
        clock = SimulatedClock()
        authority = LeaseAuthority(database_path, clock=clock)
        admission = ResultAdmission(database_path, clock)
        counters = {"schedules": schedules, "stale_rejections": 0, "idempotent_retries": 0}

        for index in range(schedules):
            task_id = f"verify-{index:05d}"
            first_worker = f"worker-{rng.randrange(18)}"
            second_worker = f"worker-{rng.randrange(18)}"
            if second_worker == first_worker:
                second_worker = f"worker-{(int(first_worker.removeprefix('worker-')) + 1) % 18}"

            first = authority.acquire(task_id, "attempt-0", first_worker, 2.0)
            _require(first is not None, "initial acquisition failed")
            first_adapter = _adapter(first, authority, admission)

            if rng.randrange(2):
                clock.advance(0.25)
                renewed = first_adapter.heartbeat(2.0)
                _require(renewed is not None, "live heartbeat was rejected")
                first = renewed
                first_adapter = _adapter(first, authority, admission)

            if index % 4 == 0:
                superseded_adapter = first_adapter
                transferred = authority.transfer(task_id, "attempt-transfer", second_worker, 2.0)
                _require(transferred.epoch == first.epoch + 1, "transfer did not increase epoch")
                _require(
                    superseded_adapter.heartbeat(2.0) is None,
                    "transfer did not fence the previous worker",
                )
                superseded_result = superseded_adapter.publish_result(
                    {"schedule": index, "owner": "transferred-away"}
                )
                _require(
                    superseded_result.status is AdmissionStatus.STALE,
                    "transferred worker published a result",
                )
                counters["stale_rejections"] += 1
                first = transferred
                first_adapter = _adapter(first, authority, admission)
                second_worker = f"worker-{(int(second_worker.removeprefix('worker-')) + 1) % 18}"

            clock.advance_to(first.expires_at)
            restarted_authority = LeaseAuthority(database_path, clock=clock)
            authority = restarted_authority
            successor = authority.acquire(task_id, "attempt-current", second_worker, 2.0)
            _require(successor is not None, "expired lease could not be acquired")
            _require(successor.epoch == first.epoch + 1, "successor epoch did not increase")

            stale_heartbeat = first_adapter.heartbeat(2.0)
            _require(stale_heartbeat is None, "delayed heartbeat renewed a superseded lease")
            stale_result = first_adapter.publish_result({"schedule": index, "owner": "stale"})
            _require(stale_result.status is AdmissionStatus.STALE, "stale result was admitted")
            counters["stale_rejections"] += 1

            current_adapter = _adapter(successor, authority, admission)
            expected_payload = {"schedule": index, "owner": "current", "choice": rng.randrange(4)}
            committed = current_adapter.publish_result(expected_payload)
            _require(committed.status is AdmissionStatus.ACCEPTED, "current result was rejected")
            duplicate = current_adapter.publish_result(expected_payload)
            _require(duplicate.status is AdmissionStatus.IDEMPOTENT, "duplicate was not idempotent")
            counters["idempotent_retries"] += 1
            conflict = current_adapter.publish_result({"schedule": index, "owner": "conflict"})
            _require(
                conflict.status is AdmissionStatus.CONFLICT,
                "conflicting result was not reported",
            )
            _require(
                admission.ledger()[-1]["task_id"] == task_id,
                "ledger ordering is inconsistent",
            )

            clock.advance(0.001)

    return counters


def simulate(
    workers: int = 18,
    tasks: int = 10_000,
    seed: int = 7319,
    inject_expiry: bool = False,
    restart_authority: bool = False,
    assert_no_stale_commits: bool = False,
) -> dict[str, Any]:
    """Run delayed workers through expiry, ownership theft, and partition healing."""
    if workers < 2:
        raise ValueError("workers must be at least two")
    if tasks < 1:
        raise ValueError("tasks must be positive")

    rng = random.Random(seed)
    with tempfile.TemporaryDirectory(prefix=".execution-leases-simulate-", dir=Path.cwd()) as temp:
        database_path = Path(temp) / "authority.sqlite"
        clock = SimulatedClock()
        authority = LeaseAuthority(database_path, clock=clock)
        admission = ResultAdmission(database_path, clock)
        stale_commits = 0
        stale_rejections = 0
        duplicate_publications = 0
        conflicting_publications = 0

        for index in range(tasks):
            task_id = f"task-{index:05d}"
            old_worker_index = rng.randrange(workers)
            new_worker_index = (old_worker_index + 1 + rng.randrange(workers - 1)) % workers
            old_worker = f"worker-{old_worker_index:02d}"
            new_worker = f"worker-{new_worker_index:02d}"
            first = authority.acquire(task_id, "attempt-0", old_worker, 2.0)
            _require(first is not None, "initial acquisition failed")
            old_adapter = _adapter(first, authority, admission)

            if restart_authority and index == tasks // 2:
                authority = LeaseAuthority(database_path, clock=clock)
            if inject_expiry:
                clock.advance_to(first.expires_at)
                successor = authority.acquire(task_id, "attempt-1", new_worker, 2.0)
            else:
                successor = authority.transfer(task_id, "attempt-1", new_worker, 2.0)
            _require(successor is not None, "successor lease could not be issued")
            _require(successor.epoch == first.epoch + 1, "stolen lease did not advance the epoch")

            delayed_heartbeat = old_adapter.heartbeat(2.0)
            _require(delayed_heartbeat is None, "delayed heartbeat extended an expired lease")
            stale = old_adapter.publish_result({"task_id": task_id, "writer": "partitioned"})
            if stale.status is AdmissionStatus.ACCEPTED:
                stale_commits += 1
            if stale.status is AdmissionStatus.STALE:
                stale_rejections += 1

            current_adapter = _adapter(successor, authority, admission)
            authoritative_payload = {
                "task_id": task_id,
                "value": rng.getrandbits(64),
                "seed": seed,
            }
            accepted = current_adapter.publish_result(authoritative_payload)
            _require(
                accepted.status is AdmissionStatus.ACCEPTED,
                "current result was not committed",
            )
            duplicate = current_adapter.publish_result(authoritative_payload)
            _require(
                duplicate.status is AdmissionStatus.IDEMPOTENT,
                "duplicate publication changed result",
            )
            duplicate_publications += 1
            conflict = current_adapter.publish_result({"task_id": task_id, "writer": "conflict"})
            _require(conflict.status is AdmissionStatus.CONFLICT, "conflict overwrote result")
            conflicting_publications += 1

            # A partitioned worker retries its stale payload after healing. The
            # task result is already committed, so the attempt is reported as a conflict.
            healed_retry = old_adapter.publish_result({"task_id": task_id, "writer": "partitioned"})
            _require(
                healed_retry.status is AdmissionStatus.CONFLICT,
                "healed stale retry changed result",
            )
            clock.advance(0.001)

        ledger = admission.ledger()
        _require(len(ledger) == tasks, "authoritative ledger lost or duplicated task results")
        _require(all(row["epoch"] >= 2 for row in ledger), "ledger contains an unfenced result")
        if assert_no_stale_commits and stale_commits:
            raise AssertionError(f"{stale_commits} stale workers committed authoritative results")
        return {
            "version": 1,
            "seed": seed,
            "workers": workers,
            "tasks": tasks,
            "checks": {
                "stale_commits": stale_commits,
                "stale_rejections": stale_rejections,
                "duplicate_publications": duplicate_publications,
                "conflicting_publications": conflicting_publications,
                "assert_no_stale_commits": assert_no_stale_commits,
            },
            "authoritative_results": ledger,
        }


def _adapter(
    lease: Lease,
    authority: LeaseAuthority,
    admission: ResultAdmission,
) -> WorkerLeaseAdapter:
    context = LeaseContext(lease.task_id, lease.attempt_id, lease.worker_id, lease.epoch)
    return WorkerLeaseAdapter(context, _SimulationTransport(authority, admission))


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
