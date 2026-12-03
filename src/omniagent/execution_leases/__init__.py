"""Durable, fenced task leases and transactional result admission."""

from omniagent.execution_leases.authority import Lease, LeaseAuthority
from omniagent.execution_leases.results import (
    AdmissionResult,
    AdmissionStatus,
    ResultAdmission,
)

__all__ = [
    "AdmissionResult",
    "AdmissionStatus",
    "Lease",
    "LeaseAuthority",
    "ResultAdmission",
]
