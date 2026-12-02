"""Subprocess execution with bounded output and process-group cleanup."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from .model import (
    CapabilityDiagnostic,
    ExecutionOutcome,
    ExecutionRequest,
    LifecycleState,
    TerminationReason,
)

try:
    import resource
except ImportError:  # pragma: no cover - exercised on non-POSIX hosts
    resource = None


@dataclass
class CancellationToken:
    """Thread-safe cancellation signal for an in-flight request."""

    _event: threading.Event

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


def _capability_diagnostics(request: ExecutionRequest) -> tuple[CapabilityDiagnostic, ...]:
    result: list[CapabilityDiagnostic] = []
    for name, requested in (("memory_bytes", request.limits.memory_bytes),
                            ("process_count", request.limits.process_count)):
        if requested is None:
            continue
        primitive = "RLIMIT_AS" if name == "memory_bytes" else "RLIMIT_NPROC"
        available = os.name == "posix" and resource is not None and hasattr(resource, primitive)
        detail = (
            "enforced with POSIX rlimit"
            if available
            else "requested isolation primitive unavailable"
        )
        result.append(CapabilityDiagnostic(name, available, available, detail))
    group_available = hasattr(os, "setsid")
    detail = "isolated process group" if group_available else "unavailable"
    result.append(CapabilityDiagnostic("process_group", group_available, group_available, detail))
    return tuple(result)


def _limits_setup(request: ExecutionRequest):
    memory = request.limits.memory_bytes
    process_count = request.limits.process_count
    if resource is None or (memory is None and process_count is None):
        return None

    def apply() -> None:
        if memory is not None and hasattr(resource, "RLIMIT_AS"):
            resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        if process_count is not None and hasattr(resource, "RLIMIT_NPROC"):
            resource.setrlimit(resource.RLIMIT_NPROC, (process_count, process_count))

    return apply


def _signal_group(process: subprocess.Popen[bytes], sig: int) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, sig)
        elif sig == signal.SIGTERM:
            process.terminate()
        else:
            process.kill()
    except ProcessLookupError:
        pass


def _peak_memory_bytes(pid: int) -> int | None:
    """Read Linux VmHWM while procfs still exposes the child."""
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8") as status:
            for line in status:
                if line.startswith("VmHWM:"):
                    match = re.search(r"\d+", line)
                    return int(match.group()) * 1024 if match else None
    except OSError:
        return None
    return None


def execute(
    request: ExecutionRequest, *, cancellation: CancellationToken | None = None
) -> ExecutionOutcome:
    """Run one command, always bounding captured bytes and cleaning descendants."""
    started = time.monotonic()
    diagnostics = _capability_diagnostics(request)
    stdout = bytearray()
    stderr = bytearray()
    output_lock = threading.Lock()
    output_exceeded = threading.Event()
    output_count = 0
    max_output = request.limits.output_bytes

    def drain(stream, destination: bytearray) -> None:
        nonlocal output_count
        while chunk := stream.read(8192):
            with output_lock:
                remaining = max(0, max_output - output_count)
                destination.extend(chunk[:remaining])
                output_count += min(len(chunk), remaining)
                if len(chunk) > remaining:
                    output_exceeded.set()

    try:
        process = subprocess.Popen(
            request.command,
            cwd=request.cwd,
            env={**os.environ, **dict(request.environment)},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=(os.name == "posix"),
            preexec_fn=_limits_setup(request) if os.name == "posix" else None,
        )
    except (OSError, ValueError) as error:
        return ExecutionOutcome(
            request.request_id,
            LifecycleState.FAILED,
            TerminationReason.START_ERROR,
            None,
            "",
            str(error)[:max_output],
            0,
            time.monotonic() - started,
            None,
            request.limits.process_count,
            False,
            diagnostics,
        )

    assert process.stdout is not None and process.stderr is not None
    readers = [threading.Thread(target=drain, args=(process.stdout, stdout), daemon=True),
               threading.Thread(target=drain, args=(process.stderr, stderr), daemon=True)]
    for reader in readers:
        reader.start()

    deadline = started + request.limits.wall_time_seconds
    reason: TerminationReason | None = None
    forced = False
    peak_memory = None
    while process.poll() is None:
        peak_memory = _peak_memory_bytes(process.pid) or peak_memory
        if cancellation is not None and cancellation.cancelled:
            reason = TerminationReason.CANCELLED
            break
        if output_exceeded.is_set():
            reason = TerminationReason.OUTPUT_LIMIT
            break
        if time.monotonic() >= deadline:
            reason = TerminationReason.TIMEOUT
            break
        time.sleep(0.005)

    if reason is not None:
        _signal_group(process, signal.SIGTERM)
        try:
            process.wait(timeout=request.limits.termination_grace_seconds)
        except subprocess.TimeoutExpired:
            forced = True
            _signal_group(process, signal.SIGKILL)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        # A descendant may keep pipes open after the direct child exits.
        if os.name == "posix":
            _signal_group(process, signal.SIGKILL)

    for reader in readers:
        reader.join(timeout=2)
    if reason is None and output_exceeded.is_set():
        reason = TerminationReason.OUTPUT_LIMIT
    peak_memory = _peak_memory_bytes(process.pid) or peak_memory
    for stream in (process.stdout, process.stderr):
        stream.close()

    if reason is None:
        reason = (
            TerminationReason.EXITED
            if process.returncode == 0
            else TerminationReason.NONZERO_EXIT
        )
    state = {
        TerminationReason.EXITED: LifecycleState.SUCCEEDED,
        TerminationReason.NONZERO_EXIT: LifecycleState.FAILED,
        TerminationReason.TIMEOUT: LifecycleState.TIMED_OUT,
        TerminationReason.CANCELLED: LifecycleState.CANCELLED,
        TerminationReason.OUTPUT_LIMIT: LifecycleState.LIMIT_EXCEEDED,
    }[reason]
    return ExecutionOutcome(
        request.request_id, state, reason, process.returncode,
        stdout.decode("utf-8", errors="replace"), stderr.decode("utf-8", errors="replace"),
        output_count, time.monotonic() - started, peak_memory, request.limits.process_count,
        forced or reason != TerminationReason.EXITED, diagnostics,
    )


def supervise(request: ExecutionRequest, *, cancellation: CancellationToken | None = None,
              on_state: Callable[[LifecycleState], None] | None = None) -> ExecutionOutcome:
    """Lifecycle-aware entry point for orchestration callers."""
    if on_state is not None:
        on_state(LifecycleState.CREATED)
        on_state(LifecycleState.STARTING)
        on_state(LifecycleState.RUNNING)
    outcome = execute(request, cancellation=cancellation)
    if on_state is not None:
        if outcome.reason == TerminationReason.CANCELLED:
            on_state(LifecycleState.CANCELLING)
        elif outcome.forced_termination:
            on_state(LifecycleState.TERMINATING)
        on_state(outcome.state)
    return outcome
