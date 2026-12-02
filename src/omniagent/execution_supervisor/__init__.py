"""Supervised subprocess execution with explicit limits and outcomes."""

from .model import (
    CapabilityDiagnostic,
    ExecutionOutcome,
    ExecutionRequest,
    LifecycleState,
    ResourceLimits,
    TerminationReason,
)
from .supervisor import CancellationToken, execute, supervise

__all__ = [
    "CancellationToken", "CapabilityDiagnostic", "ExecutionOutcome", "ExecutionRequest",
    "LifecycleState", "ResourceLimits", "TerminationReason", "execute", "supervise",
]
