"""Deterministic lease state machine and fenced result persistence."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Protocol


class LeaseError(ValueError):
    """Invalid lease transition or operation."""


class StaleFence(LeaseError):
    """A write used a fencing token older than the stored token."""


class LogicalClock(Protocol):
    def now(self) -> int: ...


class FailureInjector(Protocol):
    def fail(self, point: str) -> bool: ...


class Persistence(Protocol):
    def commit(self, key: str, token: int, value: str) -> None: ...


@dataclass(frozen=True)
class Lease:
    worker: str
    token: int
    expires_at: int
    active: bool = True


@dataclass(frozen=True)
class Event:
    sequence: int
    kind: str
    worker: str
    token: int
    tick: int
    expires_at: int | None = None
    key: str | None = None
    value: str | None = None


class InMemoryPersistence:
    """Reference store that atomically rejects stale fencing tokens."""

    def __init__(self) -> None:
        self.values: dict[str, tuple[int, str]] = {}
        self.highest_token = 0

    def commit(self, key: str, token: int, value: str) -> None:
        if token < self.highest_token:
            raise StaleFence("stale_fencing_token")
        previous = self.values.get(key)
        if previous is not None and token < previous[0]:
            raise StaleFence("stale_fencing_token")
        self.values[key] = (token, value)
        self.highest_token = max(self.highest_token, token)


class LeaseCoordinator:
    """Single-stream deterministic state machine, replayable from its events."""

    def __init__(self, clock: LogicalClock, persistence: Persistence | None = None,
                 failures: FailureInjector | None = None) -> None:
        self.clock = clock
        self.persistence = persistence if persistence is not None else InMemoryPersistence()
        self.failures = failures
        self.leases: dict[str, Lease] = {}
        self.events: list[Event] = []
        self.next_token = 1

    def _event(self, kind: str, worker: str, token: int,
               expires_at: int | None = None, key: str | None = None,
               value: str | None = None, tick: int | None = None) -> None:
        self.events.append(Event(
            len(self.events) + 1, kind, worker, token,
            self.clock.now() if tick is None else tick, expires_at, key, value
        ))

    def _inject(self, point: str) -> None:
        if self.failures is not None and self.failures.fail(point):
            raise LeaseError(f"injected_failure:{point}")

    def acquire(self, worker: str, ttl: int) -> Lease:
        if not worker or ttl <= 0:
            raise LeaseError("worker_and_positive_ttl_required")
        current = self.leases.get(worker)
        if current and current.active and self.clock.now() < current.expires_at:
            raise LeaseError("lease_already_active")
        now = self.clock.now()
        self._inject("acquire")
        lease = Lease(worker, self.next_token, now + ttl)
        self.next_token += 1
        self.leases[worker] = lease
        self._event("acquire", worker, lease.token, lease.expires_at)
        return lease

    def renew(self, worker: str, token: int, ttl: int) -> Lease:
        self._require(worker, token)
        if ttl <= 0:
            raise LeaseError("positive_ttl_required")
        now = self.clock.now()
        self._inject("renew")
        renewed = Lease(worker, self.next_token, now + ttl)
        self.next_token += 1
        self.leases[worker] = renewed
        self._event("renew", worker, renewed.token, renewed.expires_at)
        return renewed

    def expire(self) -> list[Lease]:
        expired = []
        now = self.clock.now()
        for worker, lease in sorted(self.leases.items()):
            if lease.active and now >= lease.expires_at:
                ended = Lease(worker, lease.token, lease.expires_at, False)
                self.leases[worker] = ended
                self._event("expire", worker, lease.token, lease.expires_at, tick=now)
                expired.append(ended)
        return expired

    def revoke(self, worker: str, token: int) -> Lease:
        lease = self._require(worker, token)
        self._inject("revoke")
        ended = Lease(worker, lease.token, lease.expires_at, False)
        self.leases[worker] = ended
        self._event("revoke", worker, token, lease.expires_at)
        return ended

    def commit(self, worker: str, token: int, key: str, value: str) -> None:
        lease = self._require(worker, token)
        self._inject("commit")
        self.persistence.commit(key, lease.token, value)
        self._event("commit", worker, token, lease.expires_at, key, value)

    def _require(self, worker: str, token: int) -> Lease:
        lease = self.leases.get(worker)
        if lease is None or not lease.active or self.clock.now() >= lease.expires_at:
            raise LeaseError("lease_inactive_or_expired")
        if lease.token != token:
            raise StaleFence("stale_fencing_token")
        return lease

    @classmethod
    def replay(cls, clock: LogicalClock, events: list[Event],
               persistence: Persistence | None = None) -> LeaseCoordinator:
        coordinator = cls(clock, persistence)
        for event in events:
            if event.sequence != len(coordinator.events) + 1:
                raise LeaseError("non_contiguous_event_sequence")
            if event.kind not in {"acquire", "renew", "expire", "revoke", "commit"}:
                raise LeaseError("unknown_event_kind")
            if event.kind in {"acquire", "renew"}:
                if event.token < coordinator.next_token:
                    raise LeaseError("non_monotonic_fencing_token")
                current = coordinator.leases.get(event.worker)
                if event.kind == "renew" and (
                    current is None or not current.active or current.token >= event.token
                ):
                    raise LeaseError("invalid_renew_event")
                if event.kind == "acquire" and current is not None and current.active:
                    raise LeaseError("invalid_acquire_event")
                expires_at = event.expires_at
                if expires_at is None:
                    # Older event streams did not store lease expiry.
                    expires_at = 2**63 - 1
                coordinator.leases[event.worker] = Lease(event.worker, event.token, expires_at)
                coordinator.next_token = max(coordinator.next_token, event.token + 1)
            elif event.kind in {"expire", "revoke"}:
                lease = coordinator.leases.get(event.worker)
                if lease is None or not lease.active or lease.token != event.token:
                    raise LeaseError("invalid_terminal_lease_event")
                if event.kind == "expire" and event.tick < lease.expires_at:
                    raise LeaseError("premature_expiry_event")
                if event.kind == "revoke" and event.tick >= lease.expires_at:
                    raise LeaseError("invalid_revoke_event")
                coordinator.leases[event.worker] = Lease(
                    event.worker, lease.token, lease.expires_at, False
                )
            elif event.kind == "commit":
                lease = coordinator.leases.get(event.worker)
                if (lease is None or not lease.active or lease.token != event.token
                        or event.tick >= lease.expires_at or event.key is None
                        or event.value is None):
                    raise LeaseError("invalid_commit_event")
                if event.tick < 0:
                    raise LeaseError("invalid_commit_event")
                coordinator.persistence.commit(event.key, event.token, event.value)
            coordinator.events.append(event)
        return coordinator

    def history(self) -> list[dict[str, object]]:
        return [asdict(event) for event in self.events]
