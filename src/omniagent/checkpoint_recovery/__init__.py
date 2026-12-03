"""Crash-recoverable checkpoints for long-running agent executions.

The implementation shares the versioned checkpoint model and trace reconciliation
used by :mod:`omniagent.checkpoints`.
"""

from ..checkpoints import (
    Checkpoint,
    CheckpointStore,
    RecoveryPlan,
    RestoreCoordinator,
    RestoreResult,
    SideEffectCheckpoint,
    TaskCheckpoint,
    plan_recovery,
)
from .coordinator import CausalRecoveryCoordinator
from .ledger_store import CausalLedgerStore
from .position import (
    CausalPosition,
    capture_causal_position,
    events_at_position,
    verify_causal_position,
)

__all__ = [
    "Checkpoint",
    "CheckpointStore",
    "RecoveryPlan",
    "RestoreCoordinator",
    "RestoreResult",
    "TaskCheckpoint",
    "SideEffectCheckpoint",
    "plan_recovery",
    "CausalPosition",
    "CausalLedgerStore",
    "CausalRecoveryCoordinator",
    "capture_causal_position",
    "events_at_position",
    "verify_causal_position",
]
