"""Typed dependency-aware joins for parallel agent branches."""

from .adapter import join_orchestration_results
from .core import AgentJoin, Branch, BranchOutcome, BranchState, JoinPolicy, JoinResult

__all__ = ["AgentJoin", "Branch", "BranchOutcome", "BranchState", "JoinPolicy", "JoinResult",
           "join_orchestration_results"]
