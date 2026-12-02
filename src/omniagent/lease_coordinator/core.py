"""Deterministic, replayable leases with monotonically increasing fencing tokens."""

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
    """Atomic persistence boundary for results and their highest observed fence."""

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
        if not key or not isinstance(key, str):
            raise LeaseError("key_must_be_non_empty")
        if isinstance(token, bool) or not isinstance(token, int) or token < 1:
            raise LeaseError("token_must_be_positive_integer")
        if not isinstance(value, str):
            raise LeaseError("value_must_be_string")
        if token < self.highest_token:
            raise StaleFence("stale_fencing_token")
        previous = self.values.get(key)
        if previous is not None and token < previous[0]:
            raise StaleFence("stale_fencing_token")
        self.values[key] = (token, value)
        self.highest_token = max(self.highest_token, token)


class LeaseCoordinator:
    """Single-stream deterministic state machine, replayable from its events."""

    def __init__(
        self,
        clock: LogicalClock,
        persistence: Persistence | None = None,
        failures: FailureInjector | None = None,
    ) -> None:
        self.clock = clock
        self.persistence = persistence if persistence is not None else InMemoryPersistence()
        self.failures = failures
        self.leases: dict[str, Lease] = {}
        self.events: list[Event] = []
        self.next_token = 1

    def _now(self) -> int:
        tick = self.clock.now()
        if isinstance(tick, bool) or not isinstance(tick, int) or tick < 0:
            raise LeaseError("logical_clock_must_return_non_negative_integer")
        return tick

    def _event(
        self,
        kind: str,
        worker: str,
        token: int,
        expires_at: int | None = None,
        key: str | None = None,
        value: str | None = None,
        tick: int | None = None,
    ) -> None:
        self.events.append(
            Event(
                len(self.events) + 1,
                kind,
                worker,
                token,
                self._now() if tick is None else tick,
                expires_at,
                key,
                value,
            )
        )

    def _inject(self, point: str) -> None:
        if self.failures is not None and self.failures.fail(point):
            raise LeaseError(f"injected_failure:{point}")

    @staticmethod
    def _validate_worker(worker: str) -> None:
        if not isinstance(worker, str) or not worker.strip():
            raise LeaseError("worker_must_be_non_empty")

    @staticmethod
    def _validate_ttl(ttl: int) -> None:
        if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl <= 0:
            raise LeaseError("positive_ttl_required")

    def acquire(self, worker: str, ttl: int) -> Lease:
        self._validate_worker(worker)
        self._validate_ttl(ttl)
        now = self._now()
        current = self.leases.get(worker)
        if current and current.active and now < current.expires_at:
            raise LeaseError("lease_already_active")
        self._inject("acquire")
        lease = Lease(worker, self.next_token, now + ttl)
        self.next_token += 1
        self.leases[worker] = lease
        self._event("acquire", worker, lease.token, lease.expires_at, tick=now)
        return lease

    def renew(self, worker: str, token: int, ttl: int) -> Lease:
        self._validate_ttl(ttl)
        self._require(worker, token)
        now = self._now()
        self._inject("renew")
        renewed = Lease(worker, self.next_token, now + ttl)
        self.next_token += 1
        self.leases[worker] = renewed
        self._event("renew", worker, renewed.token, renewed.expires_at, tick=now)
        return renewed

    def expire(self) -> list[Lease]:
        expired: list[Lease] = []
        now = self._now()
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
        if not isinstance(key, str) or not key.strip() or not isinstance(value, str):
            raise LeaseError("commit_requires_non_empty_key_and_string_value")
        self._inject("commit")
        self.persistence.commit(key, lease.token, value)
        self._event("commit", worker, token, lease.expires_at, key, value)

    def _require(self, worker: str, token: int) -> Lease:
        self._validate_worker(worker)
        if isinstance(token, bool) or not isinstance(token, int) or token < 1:
            raise LeaseError("token_must_be_positive_integer")
        lease = self.leases.get(worker)
        if lease is None or not lease.active or self._now() >= lease.expires_at:
            raise LeaseError("lease_inactive_or_expired")
        if lease.token != token:
            raise StaleFence("stale_fencing_token")
        return lease

    @classmethod
    def replay(
        cls,
        clock: LogicalClock,
        events: list[Event],
        persistence: Persistence | None = None,
    ) -> LeaseCoordinator:
        coordinator = cls(clock, persistence)
        last_tick = 0
        for event in events:
            if not isinstance(event, Event):
                raise LeaseError("event_must_be_typed")
            if event.sequence != len(coordinator.events) + 1:
                raise LeaseError("non_contiguous_event_sequence")
            if event.tick < last_tick or event.tick < 0:
                raise LeaseError("non_monotonic_event_time")
            last_tick = event.tick
            if not event.worker or event.token < 1:
                raise LeaseError("invalid_event_identity")
            if event.kind not in {"acquire", "renew", "expire", "revoke", "commit"}:
                raise LeaseError("unknown_event_kind")
            if event.kind in {"acquire", "renew"}:
                if event.token < coordinator.next_token:
                    raise LeaseError("non_monotonic_fencing_token")
                if event.expires_at is None or event.expires_at <= event.tick:
                    raise LeaseError("invalid_event_expiry")
                current = coordinator.leases.get(event.worker)
                if event.kind == "renew" and (
                    current is None or not current.active or current.token >= event.token
                    or event.tick >= current.expires_at
                ):
                    raise LeaseError("invalid_renew_event")
                if event.kind == "acquire" and current is not None and current.active:
                    raise LeaseError("invalid_acquire_event")
                coordinator.leases[event.worker] = Lease(
                    event.worker, event.token, event.expires_at
                )
                coordinator.next_token = event.token + 1
            elif event.kind in {"expire", "revoke"}:
                lease = coordinator.leases.get(event.worker)
                if lease is None or not lease.active or lease.token != event.token:
                    raise LeaseError("invalid_terminal_lease_event")
                if event.expires_at != lease.expires_at:
                    raise LeaseError("terminal_event_expiry_mismatch")
                if event.kind == "expire" and event.tick < lease.expires_at:
                    raise LeaseError("premature_expiry_event")
                if event.kind == "revoke" and event.tick >= lease.expires_at:
                    raise LeaseError("invalid_revoke_event")
                coordinator.leases[event.worker] = Lease(
                    event.worker, lease.token, lease.expires_at, False
                )
            elif event.kind == "commit":
                lease = coordinator.leases.get(event.worker)
                if (
                    lease is None
                    or not lease.active
                    or lease.token != event.token
                    or event.tick >= lease.expires_at
                    or event.key is None
                    or event.value is None
                ):
                    raise LeaseError("invalid_commit_event")
                if event.expires_at != lease.expires_at:
                    raise LeaseError("commit_event_expiry_mismatch")
                coordinator.persistence.commit(event.key, event.token, event.value)
            coordinator.events.append(event)
        return coordinator

    def history(self) -> list[dict[str, object]]:
        return [asdict(event) for event in self.events]
