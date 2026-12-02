"""Deterministic semantic run trace comparison."""

from .engine import compare_records
from .model import Comparison, Difference, IdentityRules, NormalizedAction, normalize

__all__ = [
    "Comparison",
    "Difference",
    "IdentityRules",
    "NormalizedAction",
    "compare_records",
    "normalize",
]
