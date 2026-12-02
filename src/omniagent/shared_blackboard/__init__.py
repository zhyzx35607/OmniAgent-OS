"""Versioned shared state for coordinated agent work."""

from .core import BlackboardConflict, Record, SharedBlackboard

__all__ = ["BlackboardConflict", "Record", "SharedBlackboard"]
