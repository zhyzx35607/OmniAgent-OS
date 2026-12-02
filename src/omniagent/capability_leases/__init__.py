"""Time-bounded, revocable capabilities for running tool operations."""

from .enforcement import (
    LeaseCancellation,
    LeaseCancelled,
    LeaseEnforcer,
    dispatch_with_legacy_handler,
)
from .model import CapabilityLease, ResourceScope
from .registry import LeaseConflict, LeaseError, LeaseNotFound, LeaseRegistry

__all__ = [
    "CapabilityLease",
    "LeaseCancellation",
    "LeaseCancelled",
    "LeaseConflict",
    "LeaseEnforcer",
    "LeaseError",
    "LeaseNotFound",
    "LeaseRegistry",
    "ResourceScope",
    "dispatch_with_legacy_handler",
]
