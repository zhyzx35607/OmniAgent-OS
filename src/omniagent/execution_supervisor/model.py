"""Typed requests, limits, lifecycle events, and terminal outcomes."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum

PROTOCOL_VERSION = 1
MAX_OUTPUT_BYTES = 16_777_216


class LifecycleState(StrEnum):
    CREATED = "created"
    STARTING = "starting"
    RUNNING = "running"
    CANCELLING = "cancelling"
    TERMINATING = "terminating"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    LIMIT_EXCEEDED = "limit_exceeded"


class TerminationReason(StrEnum):
    EXITED = "exited"
    NONZERO_EXIT = "nonzero_exit"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    OUTPUT_LIMIT = "output_limit"
    MEMORY_LIMIT = "memory_limit"
    PROCESS_LIMIT = "process_limit"
    START_ERROR = "start_error"


@dataclass(frozen=True)
class ResourceLimits:
    wall_time_seconds: float = 30.0
    memory_bytes: int | None = None
    output_bytes: int = 1_048_576
    process_count: int | None = None
    termination_grace_seconds: float = 0.2

    def __post_init__(self) -> None:
        if isinstance(self.wall_time_seconds, bool) or self.wall_time_seconds <= 0:
            raise ValueError("wall_time_seconds must be positive")
        if isinstance(self.termination_grace_seconds, bool) or self.termination_grace_seconds < 0:
            raise ValueError("termination_grace_seconds must be nonnegative")
        for name in ("memory_bytes", "output_bytes", "process_count"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < (0 if name == "output_bytes" else 1)
            ):
                raise ValueError(f"{name} has an invalid value")
        if self.output_bytes > MAX_OUTPUT_BYTES:
            raise ValueError("output_bytes exceeds maximum")


@dataclass(frozen=True)
class ExecutionRequest:
    command: tuple[str, ...]
    limits: ResourceLimits = ResourceLimits()
    cwd: str | None = None
    environment: tuple[tuple[str, str], ...] = ()
    request_id: str = "execution"
    version: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.command, (tuple, list)) or not self.command or any(
            not isinstance(part, str) or not part for part in self.command
        ):
            raise ValueError("command must be a non-empty sequence of strings")
        if not isinstance(self.limits, ResourceLimits):
            raise ValueError("limits must be ResourceLimits")
        if not self.request_id or self.version != PROTOCOL_VERSION:
            raise ValueError("invalid request identity or protocol version")
        for pair in self.environment:
            if len(pair) != 2 or not all(isinstance(value, str) for value in pair):
                raise ValueError("environment must contain string key/value pairs")


@dataclass(frozen=True)
class CapabilityDiagnostic:
    primitive: str
    available: bool
    enforced: bool
    detail: str


@dataclass(frozen=True)
class ExecutionOutcome:
    request_id: str
    state: LifecycleState
    reason: TerminationReason
    exit_code: int | None
    stdout: str
    stderr: str
    output_bytes: int
    duration_seconds: float
    peak_memory_bytes: int | None
    process_count_limit: int | None
    forced_termination: bool
    diagnostics: tuple[CapabilityDiagnostic, ...]
    version: int = PROTOCOL_VERSION

    def to_dict(self) -> dict[str, object]:
        result = asdict(self)
        result["state"] = self.state.value
        result["reason"] = self.reason.value
        result["diagnostics"] = [asdict(item) for item in self.diagnostics]
        return result
