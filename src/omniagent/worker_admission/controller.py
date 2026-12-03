"""Deterministic, backpressure-aware admission across heterogeneous workers."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction

from .models import (
    AdmissionDecision,
    AdmissionPolicy,
    DecisionReason,
    DecisionStatus,
    FairnessPolicy,
    LeaseState,
    PriorityPolicy,
    ResourceDelta,
    ResourceVector,
    TaskRequest,
    WorkerCapacity,
    WorkerState,
)


@dataclass(slots=True)
class _WorkerRuntime:
    capacity: WorkerCapacity
    available: ResourceVector
    queue_depth: int


class AdmissionController:
    """Schedule task requests against a bounded pending queue and worker snapshots.

    Each admission call is deterministic for the same worker snapshots, tasks,
    time, and policy. Tasks that cannot currently run stay in the bounded
    pending queue and receive a reasoned deferral on each scheduling pass.
    """

    def __init__(
        self,
        workers: Iterable[WorkerCapacity],
        policy: AdmissionPolicy | None = None,
    ) -> None:
        if policy is None:
            policy = AdmissionPolicy()
        if not isinstance(policy, AdmissionPolicy):
            raise ValueError("policy must be an AdmissionPolicy")
        self.policy = policy
        snapshots: dict[str, _WorkerRuntime] = {}
        for worker in workers:
            if not isinstance(worker, WorkerCapacity):
                raise ValueError("workers must contain WorkerCapacity values")
            if worker.worker_id in snapshots:
                raise ValueError(f"duplicate worker_id: {worker.worker_id}")
            snapshots[worker.worker_id] = _WorkerRuntime(
                capacity=worker,
                available=worker.available,
                queue_depth=worker.queue_depth,
            )
        self._workers = snapshots
        self._pending: dict[str, TaskRequest] = {}
        self._seen_task_ids: set[str] = set()
        self._admitted: dict[str, tuple[str, ResourceVector]] = {}
        self._tenant_service: dict[str, int] = {}
        self._sequence = 0
        self._last_now: int | None = None

    def admit(
        self, tasks: Iterable[TaskRequest], *, now: int
    ) -> tuple[AdmissionDecision, ...]:
        """Enqueue unique tasks and schedule every currently feasible request."""
        if type(now) is not int or now < 0:
            raise ValueError("now must be a non-negative integer")
        if self._last_now is not None and now < self._last_now:
            raise ValueError("admission time must be monotonic")
        self._last_now = now

        decisions: list[AdmissionDecision] = []
        candidates = dict(self._pending)
        self._pending.clear()
        for task in tasks:
            if not isinstance(task, TaskRequest):
                raise ValueError("tasks must contain TaskRequest values")
            if task.enqueued_at > now:
                raise ValueError("task enqueue time cannot be in the future")
            if task.task_id in self._seen_task_ids:
                decisions.append(self._decision(
                    task.task_id,
                    now,
                    DecisionStatus.REJECTED,
                    DecisionReason.DUPLICATE_TASK,
                ))
                continue
            self._seen_task_ids.add(task.task_id)
            permanent_reason = self._permanent_rejection(task)
            if permanent_reason is not None:
                decisions.append(self._decision(
                    task.task_id,
                    now,
                    DecisionStatus.REJECTED,
                    permanent_reason,
                ))
            else:
                candidates[task.task_id] = task

        # Repeatedly choose the highest-ranked task that has a compatible,
        # fresh worker with both resource capacity and a queue slot. Skipping
        # infeasible requests avoids one large task blocking unrelated work.
        while candidates:
            admitted: tuple[TaskRequest, _WorkerRuntime] | None = None
            for task in sorted(candidates.values(), key=self._queue_key):
                worker = self._select_worker(task, now)
                if worker is not None:
                    admitted = (task, worker)
                    break
            if admitted is None:
                break

            task, worker = admitted
            worker.available = worker.available.subtract(task.resources)
            worker.queue_depth += 1
            del candidates[task.task_id]
            self._admitted[task.task_id] = (worker.capacity.worker_id, task.resources)
            self._tenant_service[task.tenant_id] = (
                self._tenant_service.get(task.tenant_id, 0) + 1
            )
            decisions.append(self._decision(
                task.task_id,
                now,
                DecisionStatus.ADMITTED,
                DecisionReason.CAPACITY_AVAILABLE,
                worker_id=worker.capacity.worker_id,
                capacity_delta=ResourceDelta.consumed(task.resources),
            ))

        remaining = sorted(candidates.values(), key=self._queue_key)
        for index, task in enumerate(remaining):
            if index < self.policy.max_pending:
                self._pending[task.task_id] = task
                decisions.append(self._decision(
                    task.task_id,
                    now,
                    DecisionStatus.DEFERRED,
                    self._deferral_reason(task, now),
                ))
            else:
                decisions.append(self._decision(
                    task.task_id,
                    now,
                    DecisionStatus.REJECTED,
                    DecisionReason.QUEUE_FULL,
                ))
        return tuple(decisions)

    def remaining_capacity(self, worker_id: str) -> ResourceVector:
        try:
            return self._workers[worker_id].available
        except KeyError as exc:
            raise KeyError(f"unknown worker_id: {worker_id}") from exc

    def pending_task_ids(self) -> tuple[str, ...]:
        """Return pending task IDs in their current deterministic selection order."""
        return tuple(sorted(self._pending, key=lambda task_id: self._queue_key(
            self._pending[task_id]
        )))

    def complete(self, task_id: str) -> bool:
        """Release an admitted task's resources and worker queue slot once."""
        admitted = self._admitted.get(task_id)
        if admitted is None:
            return False
        worker_id, resources = admitted
        worker = self._workers.get(worker_id)
        if worker is None:
            return False
        restored = worker.available.add(resources)
        if not worker.capacity.total.fits(restored):
            raise RuntimeError("completion would exceed worker capacity")
        worker.available = restored
        if worker.queue_depth > 0:
            worker.queue_depth -= 1
        del self._admitted[task_id]
        return True

    def _decision(
        self,
        task_id: str,
        now: int,
        status: DecisionStatus,
        reason: DecisionReason,
        *,
        worker_id: str | None = None,
        capacity_delta: ResourceDelta | None = None,
    ) -> AdmissionDecision:
        if capacity_delta is None:
            capacity_delta = ResourceDelta()
        decision = AdmissionDecision(
            sequence=self._sequence,
            time=now,
            task_id=task_id,
            status=status,
            reason=reason,
            worker_id=worker_id,
            capacity_delta=capacity_delta,
            policy_id=self.policy.policy_id,
        )
        self._sequence += 1
        return decision

    def _permanent_rejection(self, task: TaskRequest) -> DecisionReason | None:
        if not self._workers:
            return None
        compatible = [
            worker for worker in self._workers.values()
            if task.capabilities <= worker.capacity.capabilities
        ]
        if not compatible:
            return DecisionReason.NO_COMPATIBLE_WORKER
        if not any(worker.capacity.total.fits(task.resources) for worker in compatible):
            return DecisionReason.RESOURCE_UNSUPPORTED
        return None

    def _queue_key(self, task: TaskRequest) -> tuple[int, int, int, str]:
        priority = (
            -task.priority
            if self.policy.priority_mode is PriorityPolicy.PRIORITY_FIRST
            else 0
        )
        tenant_service = (
            self._tenant_service.get(task.tenant_id, 0)
            if self.policy.fairness is FairnessPolicy.TENANT_ROUND_ROBIN
            else 0
        )
        return priority, tenant_service, task.enqueued_at, task.task_id

    def _select_worker(self, task: TaskRequest, now: int) -> _WorkerRuntime | None:
        candidates: list[tuple[Fraction, Fraction, str, _WorkerRuntime]] = []
        for worker_id in sorted(self._workers):
            worker = self._workers[worker_id]
            if not self._worker_ready(worker, task, now):
                continue
            if worker.queue_depth >= worker.capacity.queue_limit:
                continue
            if not worker.available.fits(task.resources):
                continue
            projected_pressure = Fraction(
                worker.queue_depth + 1, worker.capacity.queue_limit
            )
            projected = worker.available.subtract(task.resources)
            utilization = [
                Fraction(total - remaining, total)
                for total, remaining in (
                    (worker.capacity.total.cpu_millis, projected.cpu_millis),
                    (worker.capacity.total.memory_mb, projected.memory_mb),
                    (worker.capacity.total.gpu_slots, projected.gpu_slots),
                )
                if total > 0
            ]
            projected_utilization = max(utilization, default=Fraction(0, 1))
            candidates.append((projected_pressure, projected_utilization, worker_id, worker))
        if not candidates:
            return None
        return min(candidates, key=lambda entry: entry[:3])[3]

    def _worker_ready(self, worker: _WorkerRuntime, task: TaskRequest, now: int) -> bool:
        capacity = worker.capacity
        return (
            task.capabilities <= capacity.capabilities
            and capacity.state is WorkerState.ACTIVE
            and capacity.lease_state is LeaseState.HELD
            and (capacity.lease_expires_at is None or capacity.lease_expires_at > now)
            and 0 <= now - capacity.observed_at <= self.policy.capacity_ttl
        )

    def _deferral_reason(self, task: TaskRequest, now: int) -> DecisionReason:
        if not self._workers:
            return DecisionReason.NO_WORKERS
        compatible = [
            worker for worker in self._workers.values()
            if task.capabilities <= worker.capacity.capabilities
        ]
        active = [worker for worker in compatible if worker.capacity.state is WorkerState.ACTIVE]
        if not active:
            return DecisionReason.WORKER_UNAVAILABLE

        held = [worker for worker in active if worker.capacity.lease_state is LeaseState.HELD]
        if not held:
            return DecisionReason.LEASE_UNAVAILABLE
        unexpired = [
            worker for worker in held
            if worker.capacity.lease_expires_at is None or worker.capacity.lease_expires_at > now
        ]
        if not unexpired:
            return DecisionReason.LEASE_EXPIRED
        fresh = [
            worker for worker in unexpired
            if 0 <= now - worker.capacity.observed_at <= self.policy.capacity_ttl
        ]
        if not fresh:
            return DecisionReason.STALE_CAPACITY
        with_queue_slot = [
            worker for worker in fresh
            if worker.queue_depth < worker.capacity.queue_limit
        ]
        if not with_queue_slot:
            return DecisionReason.QUEUE_PRESSURE
        if not any(worker.available.fits(task.resources) for worker in with_queue_slot):
            return DecisionReason.RESOURCE_BUDGET
        return DecisionReason.WORKER_UNAVAILABLE
