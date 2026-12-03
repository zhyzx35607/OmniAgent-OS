"""Deterministic semantic run trace comparison."""

from .alignment import AlignmentOp, align_actions
from .engine import compare_records
from .model import Comparison, Difference, IdentityRules, NormalizedAction, normalize

__all__ = [
    "AlignmentOp",
    "Comparison",
    "Difference",
    "IdentityRules",
    "NormalizedAction",
    "align_actions",
    "compare_records",
    "normalize",
]
