"""Validated data models for deterministic distributed worker admission."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum


class WorkerState(StrEnum):
    ACTIVE = "active"
    DRAINING = "draining"
    LOST = "lost"


class LeaseState(StrEnum):
    HELD = "held"
    UNHELD = "unheld"


class FairnessPolicy(StrEnum):
    FIFO = "fifo"
    TENANT_ROUND_ROBIN = "tenant_round_robin"


class PriorityPolicy(StrEnum):
    PRIORITY_FIRST = "priority_first"
    FIFO = "fifo"


class DecisionStatus(StrEnum):
    ADMITTED = "admitted"
    DEFERRED = "deferred"
    REJECTED = "rejected"


class DecisionReason(StrEnum):
    CAPACITY_AVAILABLE = "capacity_available"
    RESOURCE_BUDGET = "resource_budget"
    QUEUE_PRESSURE = "queue_pressure"
    STALE_CAPACITY = "stale_capacity"
    LEASE_UNAVAILABLE = "lease_unavailable"
    LEASE_EXPIRED = "lease_expired"
    WORKER_UNAVAILABLE = "worker_unavailable"
    NO_WORKERS = "no_workers"
    NO_COMPATIBLE_WORKER = "no_compatible_worker"
    RESOURCE_UNSUPPORTED = "resource_unsupported"
    QUEUE_FULL = "queue_full"
    DUPLICATE_TASK = "duplicate_task"


@dataclass(frozen=True, slots=True, order=True)
class Capability:
    """A named, validated worker or task capability."""

    name: str

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("capability name must be a non-empty string")
        object.__setattr__(self, "name", self.name.strip())


def _capability_set(values: Iterable[str | Capability]) -> frozenset[Capability]:
    if isinstance(values, str):
        raise ValueError("capabilities must be a collection of names")
    try:
        result = frozenset(
            value if isinstance(value, Capability) else Capability(value) for value in values
        )
    except TypeError as exc:
        raise ValueError("capabilities must be an iterable of names") from exc
    return result


@dataclass(frozen=True, slots=True)
class ResourceVector:
    """Non-negative integral resource quantities; CPU is measured in millicores."""

    cpu_millis: int
    memory_mb: int
    gpu_slots: int = 0

    def __post_init__(self) -> None:
        for name, value in (
            ("cpu_millis", self.cpu_millis),
            ("memory_mb", self.memory_mb),
            ("gpu_slots", self.gpu_slots),
        ):
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")

    def fits(self, other: ResourceVector) -> bool:
        """Return whether this vector can satisfy ``other`` component by component."""
        return (
            self.cpu_millis >= other.cpu_millis
            and self.memory_mb >= other.memory_mb
            and self.gpu_slots >= other.gpu_slots
        )

    def subtract(self, other: ResourceVector) -> ResourceVector:
        if not self.fits(other):
            raise ValueError("resource subtraction would make capacity negative")
        return ResourceVector(
            self.cpu_millis - other.cpu_millis,
            self.memory_mb - other.memory_mb,
            self.gpu_slots - other.gpu_slots,
        )

    def add(self, other: ResourceVector) -> ResourceVector:
        return ResourceVector(
            self.cpu_millis + other.cpu_millis,
            self.memory_mb + other.memory_mb,
            self.gpu_slots + other.gpu_slots,
        )

    def to_dict(self) -> dict[str, int]:
        return {
            "cpu_millis": self.cpu_millis,
            "memory_mb": self.memory_mb,
            "gpu_slots": self.gpu_slots,
        }


@dataclass(frozen=True, slots=True)
class ResourceDelta:
    """Signed change in available resources; negative values indicate consumption."""

    cpu_millis: int = 0
    memory_mb: int = 0
    gpu_slots: int = 0

    def __post_init__(self) -> None:
        for name, value in (
            ("cpu_millis", self.cpu_millis),
            ("memory_mb", self.memory_mb),
            ("gpu_slots", self.gpu_slots),
        ):
            if type(value) is not int:
                raise ValueError(f"{name} delta must be an integer")

    @classmethod
    def consumed(cls, resources: ResourceVector) -> ResourceDelta:
        return cls(-resources.cpu_millis, -resources.memory_mb, -resources.gpu_slots)

    def apply(self, resources: ResourceVector) -> ResourceVector:
        values = (
            resources.cpu_millis + self.cpu_millis,
            resources.memory_mb + self.memory_mb,
            resources.gpu_slots + self.gpu_slots,
        )
        if any(value < 0 for value in values):
            raise ValueError("resource delta would make capacity negative")
        return ResourceVector(*values)

    def to_dict(self) -> dict[str, int]:
        return {
            "cpu_millis": self.cpu_millis,
            "memory_mb": self.memory_mb,
            "gpu_slots": self.gpu_slots,
        }


@dataclass(frozen=True, slots=True)
class TaskRequest:
    task_id: str
    tenant_id: str
    resources: ResourceVector
    capabilities: frozenset[Capability] | frozenset[str] = frozenset()
    priority: int = 0
    enqueued_at: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id must be a non-empty string")
        if not isinstance(self.tenant_id, str) or not self.tenant_id.strip():
            raise ValueError("tenant_id must be a non-empty string")
        if not isinstance(self.resources, ResourceVector):
            raise ValueError("resources must be a ResourceVector")
        if type(self.priority) is not int:
            raise ValueError("priority must be an integer")
        if type(self.enqueued_at) is not int or self.enqueued_at < 0:
            raise ValueError("enqueued_at must be a non-negative integer")
        object.__setattr__(self, "capabilities", _capability_set(self.capabilities))


@dataclass(frozen=True, slots=True)
class WorkerCapacity:
    worker_id: str
    total: ResourceVector
    available: ResourceVector
    capabilities: frozenset[Capability] | frozenset[str] = frozenset()
    queue_depth: int = 0
    queue_limit: int = 100
    state: WorkerState = WorkerState.ACTIVE
    lease_state: LeaseState = LeaseState.HELD
    observed_at: int = 0
    lease_expires_at: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.worker_id, str) or not self.worker_id.strip():
            raise ValueError("worker_id must be a non-empty string")
        if not isinstance(self.total, ResourceVector) or not isinstance(
            self.available, ResourceVector
        ):
            raise ValueError("total and available must be ResourceVector values")
        if not self.total.fits(self.available):
            raise ValueError("available resources cannot exceed total capacity")
        for name, value in (("queue_depth", self.queue_depth), ("queue_limit", self.queue_limit)):
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.queue_depth > self.queue_limit:
            raise ValueError("queue_depth cannot exceed queue_limit")
        if type(self.observed_at) is not int or self.observed_at < 0:
            raise ValueError("observed_at must be a non-negative integer")
        if self.lease_expires_at is not None and (
            type(self.lease_expires_at) is not int or self.lease_expires_at < 0
        ):
            raise ValueError("lease_expires_at must be a non-negative integer or None")
        try:
            object.__setattr__(self, "state", WorkerState(self.state))
            object.__setattr__(self, "lease_state", LeaseState(self.lease_state))
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid worker or lease state") from exc
        object.__setattr__(self, "capabilities", _capability_set(self.capabilities))


@dataclass(frozen=True, slots=True)
class AdmissionPolicy:
    policy_id: str = "worker-admission/v1"
    capacity_ttl: int = 30
    fairness: FairnessPolicy | str = FairnessPolicy.FIFO
    priority_mode: PriorityPolicy | str = PriorityPolicy.PRIORITY_FIRST
    max_pending: int = 10_000

    def __post_init__(self) -> None:
        if not isinstance(self.policy_id, str) or not self.policy_id.strip():
            raise ValueError("policy_id must be a non-empty string")
        if type(self.capacity_ttl) is not int or self.capacity_ttl < 0:
            raise ValueError("capacity_ttl must be a non-negative integer")
        if type(self.max_pending) is not int or self.max_pending < 0:
            raise ValueError("max_pending must be a non-negative integer")
        try:
            object.__setattr__(self, "fairness", FairnessPolicy(self.fairness))
            object.__setattr__(self, "priority_mode", PriorityPolicy(self.priority_mode))
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid fairness or priority policy") from exc


@dataclass(frozen=True, slots=True)
class AdmissionDecision:
    sequence: int
    time: int
    task_id: str
    status: DecisionStatus
    reason: DecisionReason
    worker_id: str | None
    capacity_delta: ResourceDelta
    policy_id: str

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 0:
            raise ValueError("sequence must be a non-negative integer")
        if type(self.time) is not int or self.time < 0:
            raise ValueError("time must be a non-negative integer")
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id must be a non-empty string")
        try:
            object.__setattr__(self, "status", DecisionStatus(self.status))
            object.__setattr__(self, "reason", DecisionReason(self.reason))
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid admission status or reason") from exc
        if self.worker_id is not None and (
            not isinstance(self.worker_id, str) or not self.worker_id.strip()
        ):
            raise ValueError("worker_id must be a non-empty string or None")
        if not isinstance(self.capacity_delta, ResourceDelta):
            raise ValueError("capacity_delta must be a ResourceDelta")
        if not isinstance(self.policy_id, str) or not self.policy_id.strip():
            raise ValueError("policy_id must be a non-empty string")
        zero_delta = self.capacity_delta == ResourceDelta()
        if self.status is DecisionStatus.ADMITTED:
            if self.worker_id is None or self.reason is not DecisionReason.CAPACITY_AVAILABLE:
                raise ValueError("admitted decisions require a worker and available capacity")
            if any(value > 0 for value in (
                self.capacity_delta.cpu_millis,
                self.capacity_delta.memory_mb,
                self.capacity_delta.gpu_slots,
            )):
                raise ValueError("admitted decisions cannot increase available capacity")
        else:
            if self.worker_id is not None or not zero_delta:
                raise ValueError("non-admitted decisions cannot assign a worker or capacity delta")
            if self.reason is DecisionReason.CAPACITY_AVAILABLE:
                raise ValueError("non-admitted decisions cannot report available capacity")

    def to_dict(self) -> dict[str, object]:
        return {
            "sequence": self.sequence,
            "time": self.time,
            "task_id": self.task_id,
            "status": self.status.value,
            "reason": self.reason.value,
            "worker_id": self.worker_id,
            "capacity_delta": self.capacity_delta.to_dict(),
            "policy_id": self.policy_id,
        }
