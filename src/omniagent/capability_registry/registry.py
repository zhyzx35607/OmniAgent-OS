"""Deterministic in-memory capability registry and compatibility resolver."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from threading import RLock

from .models import Capability, ExecutionConstraints, Provider, Revocation, VersionRange


class RegistryConflict(ValueError):
    """Raised when an update does not match the provider's current revision."""


class ProviderNotFound(KeyError):
    """Raised when an operation references an unknown provider."""


@dataclass(frozen=True)
class Rejection:
    provider_id: str
    code: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {"provider_id": self.provider_id, "code": self.code, "detail": self.detail}


@dataclass(frozen=True)
class Resolution:
    eligible: tuple[Provider, ...]
    rejected: tuple[Rejection, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "eligible": [provider.to_dict() for provider in self.eligible],
            "rejected": [rejection.to_dict() for rejection in self.rejected],
        }


class CapabilityRegistry:
    """Thread-safe provider catalog with compare-and-swap update revisions."""

    def __init__(self) -> None:
        self._providers: dict[str, Provider] = {}
        self._lock = RLock()

    def register(self, provider: Provider) -> Provider:
        with self._lock:
            if provider.provider_id in self._providers:
                raise RegistryConflict(f"provider already registered: {provider.provider_id}")
            if provider.revision != 1:
                raise RegistryConflict("new providers must start at revision 1")
            self._providers[provider.provider_id] = provider
            return provider

    def update(self, provider: Provider, *, expected_revision: int) -> Provider:
        with self._lock:
            current = self._providers.get(provider.provider_id)
            if current is None:
                raise ProviderNotFound(provider.provider_id)
            if current.revision != expected_revision:
                raise RegistryConflict(
                    f"revision conflict for {provider.provider_id}: expected {expected_revision}, "
                    f"found {current.revision}"
                )
            if provider.revision != current.revision + 1:
                raise RegistryConflict("updated provider revision must increment by one")
            self._providers[provider.provider_id] = provider
            return provider

    def revoke(
        self,
        provider_id: str,
        reason: str,
        *,
        expected_revision: int,
    ) -> Provider:
        with self._lock:
            current = self._providers.get(provider_id)
            if current is None:
                raise ProviderNotFound(provider_id)
            if current.revision != expected_revision:
                raise RegistryConflict(
                    f"revision conflict for {provider_id}: expected {expected_revision}, "
                    f"found {current.revision}"
                )
            if not reason:
                raise ValueError("revocation reason is required")
            updated = Provider(
                provider_id=current.provider_id,
                version=current.version,
                capabilities=current.capabilities,
                constraints=current.constraints,
                revocation=Revocation(True, reason, current.revocation.revision + 1),
                revision=current.revision + 1,
            )
            self._providers[provider_id] = updated
            return updated

    def get(self, provider_id: str) -> Provider:
        with self._lock:
            try:
                return self._providers[provider_id]
            except KeyError as exc:
                raise ProviderNotFound(provider_id) from exc

    def query(self, capability: str | None = None) -> tuple[Provider, ...]:
        with self._lock:
            values = tuple(self._providers[key] for key in sorted(self._providers))
        if capability is None:
            return values
        return tuple(p for p in values if any(c.name == capability for c in p.capabilities))

    def resolve(
        self,
        requested: Iterable[Capability],
        *,
        version_ranges: dict[str, VersionRange] | None = None,
        constraints: ExecutionConstraints | None = None,
    ) -> Resolution:
        required = tuple(sorted(requested, key=lambda cap: cap.name))
        ranges = version_ranges or {}
        requested_constraints = constraints or ExecutionConstraints()
        eligible: list[Provider] = []
        rejected: list[Rejection] = []
        for provider in self.query():
            reason = _rejection(provider, required, ranges, requested_constraints)
            if reason is None:
                eligible.append(provider)
            else:
                rejected.append(Rejection(provider.provider_id, reason[0], reason[1]))
        return Resolution(tuple(eligible), tuple(rejected))


def _rejection(
    provider: Provider,
    requested: tuple[Capability, ...],
    ranges: dict[str, VersionRange],
    constraints: ExecutionConstraints,
) -> tuple[str, str] | None:
    if provider.revocation.revoked:
        return "revoked", provider.revocation.reason or "provider revoked"
    available = {cap.name: cap.version for cap in provider.capabilities}
    for capability in requested:
        actual = available.get(capability.name)
        if actual is None:
            return "missing_capability", capability.name
        version_range = ranges.get(capability.name)
        if version_range is not None and not version_range.contains(actual):
            return "capability_version", f"{capability.name} {actual} is outside requested range"
    if constraints.platforms and not constraints.platforms.intersection(
        provider.constraints.platforms
    ):
        return "platform", "no requested platform is supported"
    provider_labels = dict(provider.constraints.labels)
    for key, value in constraints.labels:
        if provider_labels.get(key) != value:
            return "label", f"required label {key}={value} is unavailable"
    if (
        constraints.max_memory_mb is not None
        and provider.constraints.max_memory_mb is not None
        and provider.constraints.max_memory_mb > constraints.max_memory_mb
    ):
        return "memory", "provider memory requirement exceeds requested limit"
    return None
