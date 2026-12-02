"""Tool-boundary enforcement and revocation propagation to active operations."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .model import CapabilityLease, ResourceScope
from .registry import LeaseError, LeaseRegistry


class LeaseCancelled(LeaseError):
    """Raised when a cooperative operation observes revocation."""


@dataclass
class LeaseCancellation:
    """Thread-safe event passed to cooperative tool handlers."""

    _event: threading.Event
    reason: str = "lease_revoked"

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def check(self) -> None:
        if self.cancelled:
            raise LeaseCancelled(self.reason)


class LeaseEnforcer:
    """Enforces leases immediately before effects and signals running handlers."""

    def __init__(self, registry: LeaseRegistry) -> None:
        self.registry = registry
        self._lock = threading.RLock()
        self._active: dict[str, set[threading.Event]] = {}

    def dispatch(
        self,
        lease_id: str,
        *,
        generation: int,
        subject: str,
        tool: str,
        resource: ResourceScope,
        handler: Callable[..., Any],
        arguments: dict[str, Any],
    ) -> Any:
        event = threading.Event()
        with self._lock:
            self.registry.authorize(
                lease_id, generation=generation, subject=subject, tool=tool, resource=resource
            )
            self._active.setdefault(lease_id, set()).add(event)
        cancellation = LeaseCancellation(event)
        try:
            cancellation.check()
            return handler(arguments, cancellation)
        finally:
            with self._lock:
                active = self._active.get(lease_id)
                if active is not None:
                    active.discard(event)
                    if not active:
                        del self._active[lease_id]

    def revoke(self, lease_id: str, *, expected_generation: int, reason: str) -> CapabilityLease:
        with self._lock:
            lease = self.registry.revoke(
                lease_id, expected_generation=expected_generation, reason=reason
            )
            for event in self._active.get(lease_id, ()):
                event.set()
            return lease


def dispatch_with_legacy_handler(
    enforcer: LeaseEnforcer,
    lease_id: str,
    *,
    generation: int,
    subject: str,
    tool: str,
    resource: ResourceScope,
    handler: Callable[[dict[str, Any]], Any],
    arguments: dict[str, Any],
) -> Any:
    """Adapt a legacy one-argument handler while retaining boundary checks."""
    return enforcer.dispatch(
        lease_id,
        generation=generation,
        subject=subject,
        tool=tool,
        resource=resource,
        arguments=arguments,
        handler=lambda args, _cancellation: handler(args),
    )


def run_cooperative_scenario() -> dict[str, object]:
    """Run a deterministic revoke-during-operation example for the JSONL runner."""
    now = [100.0]
    registry = LeaseRegistry(lambda: now[0])
    lease = registry.issue(
        lease_id="scenario",
        issuer="operator",
        subject="agent",
        tools={"write"},
        scopes=(ResourceScope("workspace", "docs/*"),),
        ttl_seconds=10,
    )
    enforcer = LeaseEnforcer(registry)
    started, finished = threading.Event(), threading.Event()
    decisions: list[str] = []
    observed_latency: list[float] = []

    def operation(_arguments: dict[str, Any], cancellation: LeaseCancellation) -> None:
        started.set()
        while not cancellation.wait(0.001):
            pass
        observed_latency.append(time.monotonic() - revoked_at[0])
        cancellation.check()

    revoked_at = [0.0]

    def invoke() -> None:
        try:
            enforcer.dispatch(
                "scenario",
                generation=lease.generation,
                subject="agent",
                tool="write",
                resource=ResourceScope("workspace", "docs/a"),
                handler=operation,
                arguments={},
            )
        except LeaseCancelled:
            decisions.append("in_flight_cancelled")
        finally:
            finished.set()

    worker = threading.Thread(target=invoke)
    worker.start()
    started.wait()
    revoked_at[0] = time.monotonic()
    revoked = enforcer.revoke(
        "scenario", expected_generation=lease.generation, reason="operator_request"
    )
    worker.join()
    try:
        enforcer.dispatch(
            "scenario",
            generation=revoked.generation,
            subject="agent",
            tool="write",
            resource=ResourceScope("workspace", "docs/a"),
            handler=lambda _args, _token: decisions.append("effect"),
            arguments={},
        )
    except LeaseError as error:
        decisions.append(str(error))
    try:
        registry.authorize(
            "scenario",
            generation=lease.generation,
            subject="agent",
            tool="write",
            resource=ResourceScope("workspace", "docs/a"),
        )
    except LeaseError as error:
        decisions.append(str(error))
    return {
        "scenario": "revoke_during_dispatch",
        "decisions": decisions,
        "in_flight_finished": finished.is_set(),
        "revocation_latency_seconds": observed_latency[0] if observed_latency else None,
        "stale_token_rejected": "stale_generation" in decisions,
    }
