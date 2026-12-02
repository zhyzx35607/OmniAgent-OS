"""Linearizable in-memory capability lease registry."""

from __future__ import annotations

import threading
from collections.abc import Callable

from .model import CapabilityLease, ResourceScope


class LeaseError(PermissionError):
    """A lease cannot authorize the requested operation."""


class LeaseConflict(ValueError):
    """A compare-and-swap lease update used a stale generation."""


class LeaseNotFound(KeyError):
    """The requested lease does not exist."""


class LeaseRegistry:
    """Thread-safe registry with generation fencing and injectable time."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._leases: dict[str, CapabilityLease] = {}
        self._lock = threading.RLock()

    def issue(
        self,
        *,
        lease_id: str,
        issuer: str,
        subject: str,
        tools: set[str],
        scopes: tuple[ResourceScope, ...],
        ttl_seconds: float,
    ) -> CapabilityLease:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        with self._lock:
            if lease_id in self._leases:
                raise LeaseConflict(f"lease already exists: {lease_id}")
            lease = CapabilityLease(
                lease_id, issuer, subject, frozenset(tools), scopes, self._clock() + ttl_seconds, 1
            )
            self._leases[lease_id] = lease
            return lease

    def renew(
        self, lease_id: str, *, expected_generation: int, ttl_seconds: float
    ) -> CapabilityLease:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        with self._lock:
            current = self._get(lease_id)
            self._check_generation(current, expected_generation)
            if current.revoked or current.expires_at <= self._clock():
                raise LeaseError("lease_inactive")
            updated = CapabilityLease(
                current.lease_id,
                current.issuer,
                current.subject,
                current.tools,
                current.scopes,
                self._clock() + ttl_seconds,
                current.generation + 1,
            )
            self._leases[lease_id] = updated
            return updated

    def revoke(self, lease_id: str, *, expected_generation: int, reason: str) -> CapabilityLease:
        if not reason.strip():
            raise ValueError("reason must be non-empty")
        with self._lock:
            current = self._get(lease_id)
            self._check_generation(current, expected_generation)
            if current.revoked:
                raise LeaseError("lease_revoked")
            updated = CapabilityLease(
                current.lease_id,
                current.issuer,
                current.subject,
                current.tools,
                current.scopes,
                current.expires_at,
                current.generation + 1,
                True,
                reason,
            )
            self._leases[lease_id] = updated
            return updated

    def authorize(
        self,
        lease_id: str,
        *,
        generation: int,
        subject: str,
        tool: str,
        resource: ResourceScope,
    ) -> CapabilityLease:
        with self._lock:
            lease = self._get(lease_id)
            if generation != lease.generation:
                raise LeaseError("stale_generation")
            if lease.revoked:
                raise LeaseError("lease_revoked")
            if lease.expires_at <= self._clock():
                raise LeaseError("lease_expired")
            if lease.subject != subject:
                raise LeaseError("subject_mismatch")
            if tool not in lease.tools:
                raise LeaseError("tool_out_of_scope")
            if not any(scope.contains(resource) for scope in lease.scopes):
                raise LeaseError("resource_out_of_scope")
            return lease

    def current(self, lease_id: str) -> CapabilityLease:
        with self._lock:
            return self._get(lease_id)

    def _get(self, lease_id: str) -> CapabilityLease:
        try:
            return self._leases[lease_id]
        except KeyError as exc:
            raise LeaseNotFound(lease_id) from exc

    @staticmethod
    def _check_generation(lease: CapabilityLease, expected: int) -> None:
        if lease.generation != expected:
            raise LeaseConflict("stale_generation")
