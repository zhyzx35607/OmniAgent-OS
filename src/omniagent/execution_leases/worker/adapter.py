"""Immutable envelopes that carry a worker's fencing identity to the authority."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Protocol


def _identity(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


@dataclass(frozen=True)
class LeaseContext:
    """Identity attached to every heartbeat and result-publication request."""

    task_id: str
    attempt_id: str
    worker_id: str
    fencing_epoch: int

    def __post_init__(self) -> None:
        _identity(self.task_id, "task_id")
        _identity(self.attempt_id, "attempt_id")
        _identity(self.worker_id, "worker_id")
        if (
            isinstance(self.fencing_epoch, bool)
            or not isinstance(self.fencing_epoch, int)
            or self.fencing_epoch < 1
        ):
            raise ValueError("fencing_epoch must be a positive integer")


@dataclass(frozen=True)
class HeartbeatRequest:
    """A renewal request carrying the immutable identity of its lease."""

    lease: LeaseContext
    ttl_seconds: float

    def __post_init__(self) -> None:
        if not isinstance(self.lease, LeaseContext):
            raise TypeError("lease must be a LeaseContext")
        if (
            isinstance(self.ttl_seconds, bool)
            or not isinstance(self.ttl_seconds, (int, float))
            or not math.isfinite(self.ttl_seconds)
            or self.ttl_seconds <= 0
        ):
            raise ValueError("ttl_seconds must be a positive finite number")

    @property
    def task_id(self) -> str:
        return self.lease.task_id

    @property
    def attempt_id(self) -> str:
        return self.lease.attempt_id

    @property
    def worker_id(self) -> str:
        return self.lease.worker_id

    @property
    def fencing_epoch(self) -> int:
        return self.lease.fencing_epoch


@dataclass(frozen=True)
class ResultPublicationRequest:
    """A result request whose identity remains bound to the publishing attempt."""

    lease: LeaseContext
    payload: Any

    def __post_init__(self) -> None:
        if not isinstance(self.lease, LeaseContext):
            raise TypeError("lease must be a LeaseContext")

    @property
    def task_id(self) -> str:
        return self.lease.task_id

    @property
    def attempt_id(self) -> str:
        return self.lease.attempt_id

    @property
    def worker_id(self) -> str:
        return self.lease.worker_id

    @property
    def fencing_epoch(self) -> int:
        return self.lease.fencing_epoch


class WorkerLeaseTransport(Protocol):
    """Transport boundary implemented by the authority/result-admission layer."""

    def heartbeat(self, request: HeartbeatRequest) -> Any: ...

    def publish_result(self, request: ResultPublicationRequest) -> Any: ...


class WorkerLeaseAdapter:
    """Bind lease identity once, then attach it to each worker-originated request."""

    def __init__(self, lease: LeaseContext, transport: WorkerLeaseTransport) -> None:
        if not isinstance(lease, LeaseContext):
            raise TypeError("lease must be a LeaseContext")
        self._lease = lease
        self._transport = transport

    @property
    def lease(self) -> LeaseContext:
        return self._lease

    def heartbeat(self, ttl_seconds: float) -> Any:
        return self._transport.heartbeat(HeartbeatRequest(self._lease, ttl_seconds))

    def publish_result(self, payload: Any) -> Any:
        return self._transport.publish_result(ResultPublicationRequest(self._lease, payload))


class ResultAdmissionBridge:
    """Adapt a result-admission object exposing ``publish`` to worker transport."""

    def __init__(self, admission: Any) -> None:
        publish = getattr(admission, "publish", None)
        if not callable(publish):
            raise TypeError("admission must expose a callable publish method")
        self._admission = admission

    def publish_result(self, request: ResultPublicationRequest) -> Any:
        return self._admission.publish(
            request.task_id,
            request.attempt_id,
            request.worker_id,
            request.fencing_epoch,
            request.payload,
        )
