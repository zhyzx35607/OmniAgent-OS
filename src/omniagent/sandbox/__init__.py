"""Capability-based subprocess execution with bounded resources."""

# Retain the original in-process JSON-schema tool API.
from ..sandbox_legacy import PolicyDenied, Tool, ToolSandbox
from .executor import (
    ExecutionBackend,
    ExecutionReceipt,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    FailureCode,
    FilesystemAccessGuard,
    FilesystemGrant,
    LocalExecutionBackend,
    SandboxExecutor,
    SandboxPolicy,
    SandboxProfile,
    SubprocessExecutor,
)

__all__ = [
    "ExecutionBackend",
    "ExecutionReceipt",
    "ExecutionRequest",
    "ExecutionResult",
    "ExecutionStatus",
    "FailureCode",
    "FilesystemGrant",
    "FilesystemAccessGuard",
    "LocalExecutionBackend",
    "SandboxExecutor",
    "SandboxProfile",
    "SandboxPolicy",
    "SubprocessExecutor",
    "PolicyDenied",
    "Tool",
    "ToolSandbox",
]
