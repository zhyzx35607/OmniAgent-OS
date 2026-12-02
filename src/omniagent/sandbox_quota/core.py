"""Resource-bounded subprocess execution for agent tools."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

try:
    import resource
except ImportError:  # pragma: no cover - resource limits are POSIX-only
    resource = None


class TerminationReason(StrEnum):
    EXITED = "exited"
    TIMEOUT = "timeout"
    CPU_LIMIT = "cpu_limit"
    MEMORY_LIMIT = "memory_limit"
    OUTPUT_LIMIT = "output_limit"
    LAUNCH_FAILURE = "launch_failure"


@dataclass(frozen=True)
class SandboxPolicy:
    cpu_time_ms: int
    memory_bytes: int
    output_bytes: int
    wall_time_ms: int

    def __post_init__(self) -> None:
        for key, value in asdict(self).items():
            if type(value) is not int or value <= 0:
                raise ValueError(f"{key} must be a positive integer")

    def to_dict(self) -> dict[str, int]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> SandboxPolicy:
        return cls(**value)


@dataclass(frozen=True)
class InvocationResult:
    version: int
    policy: SandboxPolicy
    termination_reason: TerminationReason
    exit_code: int | None
    stdout: str
    stderr: str
    stdout_truncated: bool
    stderr_truncated: bool
    resources: dict[str, int]
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "policy": asdict(self.policy),
            "termination_reason": self.termination_reason.value,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "stdout_truncated": self.stdout_truncated,
            "stderr_truncated": self.stderr_truncated,
            "resources": self.resources,
            "error": self.error,
        }


def run_command(
    command: list[str], policy: SandboxPolicy, *, cwd: str | None = None
) -> InvocationResult:
    """Run command with bounded combined output and kill its complete process group."""
    if not command or any(not isinstance(arg, str) for arg in command):
        raise ValueError("command must be a non-empty list of strings")
    start_ns = time.monotonic_ns()
    usage_before = resource.getrusage(resource.RUSAGE_CHILDREN) if resource else None
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            preexec_fn=_resource_limits(policy) if resource and os.name == "posix" else None,
        )
    except (OSError, ValueError) as error:
        return _result(
            policy,
            TerminationReason.LAUNCH_FAILURE,
            None,
            b"",
            b"",
            False,
            False,
            start_ns,
            usage_before,
            error=str(error),
        )

    out = bytearray()
    err = bytearray()
    total = 0
    truncated_out = False
    truncated_err = False
    reason: TerminationReason | None = None
    import selectors

    selector = selectors.DefaultSelector()
    assert process.stdout is not None and process.stderr is not None
    selector.register(process.stdout, selectors.EVENT_READ, out)
    selector.register(process.stderr, selectors.EVENT_READ, err)
    try:
        while selector.get_map():
            elapsed = (time.monotonic_ns() - start_ns) / 1_000_000
            if elapsed >= policy.wall_time_ms:
                reason = TerminationReason.TIMEOUT
                _kill_group(process)
            events = selector.select(min(0.02, max(0.001, (policy.wall_time_ms - elapsed) / 1000)))
            for key, _ in events:
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                room = max(0, policy.output_bytes - total)
                key.data.extend(chunk[:room])
                total += min(len(chunk), room)
                if len(chunk) > room:
                    if key.data is out:
                        truncated_out = True
                    else:
                        truncated_err = True
                    reason = TerminationReason.OUTPUT_LIMIT
                    _kill_group(process)
            if process.poll() is not None and not selector.get_map():
                break
            if reason is not None:
                _kill_group(process)
        process.wait()
    finally:
        selector.close()
        for stream in (process.stdout, process.stderr):
            stream.close()
        if process.poll() is None:
            _kill_group(process)
            process.wait()
    if reason is None:
        if process.returncode == -getattr(signal, "SIGXCPU", 24):
            reason = TerminationReason.CPU_LIMIT
        elif process.returncode == -getattr(signal, "SIGKILL", 9):
            measured = _child_cpu_ms(start_ns, usage_before)
            reason = (
                TerminationReason.CPU_LIMIT
                if measured >= (policy.cpu_time_ms // 1000) * 1000
                else TerminationReason.MEMORY_LIMIT
            )
        else:
            reason = TerminationReason.EXITED
    return _result(
        policy,
        reason,
        process.returncode,
        bytes(out),
        bytes(err),
        truncated_out,
        truncated_err,
        start_ns,
        usage_before,
    )


def _resource_limits(policy: SandboxPolicy):
    def apply() -> None:
        cpu_seconds = max(1, (policy.cpu_time_ms + 999) // 1000)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        resource.setrlimit(resource.RLIMIT_AS, (policy.memory_bytes, policy.memory_bytes))

    return apply


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _result(
    policy,
    reason,
    exit_code,
    stdout,
    stderr,
    out_truncated,
    err_truncated,
    start_ns,
    usage_before,
    error=None,
) -> InvocationResult:
    usage_after = resource.getrusage(resource.RUSAGE_CHILDREN) if resource else None
    cpu_ms = 0
    memory = 0
    if usage_after and usage_before:
        cpu_ms = max(
            0,
            int(
                (
                    (usage_after.ru_utime + usage_after.ru_stime)
                    - (usage_before.ru_utime + usage_before.ru_stime)
                )
                * 1000
            ),
        )
        memory = max(
            0, int(usage_after.ru_maxrss * (1024 if os.uname().sysname != "Darwin" else 1))
        )
    return InvocationResult(
        1,
        policy,
        reason,
        exit_code,
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
        out_truncated,
        err_truncated,
        {
            "cpu_time_ms": cpu_ms,
            "memory_bytes": memory,
            "output_bytes": len(stdout) + len(stderr),
            "wall_time_ms": max(0, (time.monotonic_ns() - start_ns) // 1_000_000),
        },
        error,
    )


def _child_cpu_ms(start_ns, usage_before) -> int:
    if not resource or not usage_before:
        return 0
    usage_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu_seconds = (usage_after.ru_utime + usage_after.ru_stime) - (
        usage_before.ru_utime + usage_before.ru_stime
    )
    return max(0, int(cpu_seconds * 1000))


def run_json(request: dict[str, Any]) -> dict[str, Any]:
    if request.get("version") != 1:
        raise ValueError("request version must be 1")
    policy = SandboxPolicy.from_dict(request["policy"])
    return run_command(request["command"], policy, cwd=request.get("cwd")).to_dict()


def main() -> int:
    import sys

    try:
        print(json.dumps(run_json(json.load(sys.stdin)), sort_keys=True))
        return 0
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        print(
            json.dumps(
                {
                    "version": 1,
                    "error": str(error),
                    "termination_reason": TerminationReason.LAUNCH_FAILURE.value,
                }
            )
        )
        return 2
