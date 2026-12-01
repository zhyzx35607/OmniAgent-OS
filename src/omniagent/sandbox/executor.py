"""Resource-bounded subprocess execution.

Linux filesystem isolation uses bubblewrap when installed. It is deliberately
fail-closed: a profile requesting restricted filesystem access cannot silently
fall back to an unrestricted host process.
"""

from __future__ import annotations

import json
import os
import selectors
import shutil
import signal
import subprocess
import time
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from ..policy import FilesystemCapability, Policy, ResourceRequest, evaluate


class ExecutionStatus(StrEnum):
    SUCCESS = "success"
    POLICY_DENIED = "policy_denied"
    LAUNCH_FAILURE = "launch_failure"
    TIMEOUT = "timeout"
    RESOURCE_EXHAUSTED = "resource_exhausted"
    EXITED = "exited"


@dataclass(frozen=True)
class FilesystemGrant:
    path: str
    read: bool = False
    write: bool = False


@dataclass(frozen=True)
class SandboxProfile:
    """Per-run authority and limits; empty capability lists grant no access."""

    workspace: str
    filesystem: tuple[FilesystemGrant, ...] = ()
    network: bool = False
    environment: tuple[str, ...] = ("PATH", "LANG", "LC_ALL", "TZ")
    timeout_seconds: float = 5.0
    output_bytes: int = 65536
    memory_bytes: int = 0
    cpu_seconds: int = 0
    require_isolation: bool = True
    workspace_write: bool = True

    def __post_init__(self) -> None:
        workspace = Path(self.workspace).resolve()
        object.__setattr__(self, "workspace", str(workspace))
        if self.timeout_seconds <= 0 or self.output_bytes < 0:
            raise ValueError("timeout must be positive and output_bytes nonnegative")
        if self.memory_bytes < 0 or self.cpu_seconds < 0:
            raise ValueError("resource limits must be nonnegative")
        if any(not key or "=" in key for key in self.environment):
            raise ValueError("environment entries must be variable names")
        for grant in self.filesystem:
            path = Path(grant.path)
            if not path.is_absolute():
                raise ValueError("filesystem grants must use absolute paths")


@dataclass(frozen=True)
class ExecutionResult:
    status: ExecutionStatus
    command: tuple[str, ...]
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0
    output_truncated: bool = False
    reason: str = ""
    policy: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        result = asdict(self)
        result["status"] = self.status.value
        return result


class SandboxExecutor(Protocol):
    def execute(
        self,
        command: tuple[str, ...] | list[str],
        *,
        profile: SandboxProfile,
        capabilities: set[str],
        run_id: str,
    ) -> ExecutionResult: ...


def _limits(cpu_seconds: int, memory_bytes: int):
    def apply() -> None:
        import resource

        if cpu_seconds:
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        if memory_bytes:
            resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))

    return apply


class SubprocessExecutor:
    """Run commands in a new process group, with capped output and optional policy."""

    def __init__(self, policy: Policy | None = None):
        self.policy = policy

    def execute(
        self,
        command: tuple[str, ...] | list[str],
        *,
        profile: SandboxProfile,
        capabilities: set[str] | None = None,
        run_id: str = "sandbox-run",
    ) -> ExecutionResult:
        argv = tuple(command)
        started = time.monotonic()
        if not argv or any(not isinstance(arg, str) for arg in argv):
            return ExecutionResult(
                ExecutionStatus.LAUNCH_FAILURE, argv, reason="command must contain strings"
            )
        capabilities = capabilities or set()
        decision = None
        if self.policy:
            decision = evaluate(
                self.policy,
                tool="subprocess",
                capabilities=capabilities,
                run_id=run_id,
                resources=ResourceRequest(
                    cpu=profile.cpu_seconds,
                    memory_mb=profile.memory_bytes // (1024 * 1024),
                    timeout=profile.timeout_seconds,
                ),
                filesystem=tuple(
                    FilesystemCapability(grant.path, grant.read, grant.write)
                    for grant in profile.filesystem
                ),
            )
            if not decision.allowed:
                return ExecutionResult(
                    ExecutionStatus.POLICY_DENIED,
                    argv,
                    duration_seconds=time.monotonic() - started,
                    reason=decision.reason,
                    policy=decision.to_dict(),
                )
        actual_argv = argv
        bwrap = shutil.which("bwrap")
        if profile.require_isolation:
            if bwrap:
                actual_argv = self._bubblewrap(bwrap, argv, profile)
            else:
                return ExecutionResult(
                    ExecutionStatus.LAUNCH_FAILURE,
                    argv,
                    reason="required filesystem isolation unavailable (install bubblewrap)",
                )
        env = {key: os.environ[key] for key in profile.environment if key in os.environ}
        try:
            process = subprocess.Popen(
                actual_argv,
                cwd=profile.workspace,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                preexec_fn=_limits(profile.cpu_seconds, profile.memory_bytes),
            )
        except (OSError, ValueError) as exc:
            return ExecutionResult(
                ExecutionStatus.LAUNCH_FAILURE,
                argv,
                duration_seconds=time.monotonic() - started,
                reason=str(exc),
            )
        stdout, stderr, timed_out, truncated = self._collect(process, profile)
        if timed_out:
            status = ExecutionStatus.TIMEOUT
            reason = "execution timed out"
        elif process.returncode in (-signal.SIGXCPU, -signal.SIGKILL) and (
            profile.cpu_seconds or profile.memory_bytes
        ):
            status, reason = ExecutionStatus.RESOURCE_EXHAUSTED, "resource limit exceeded"
        elif process.returncode == 0:
            status, reason = ExecutionStatus.SUCCESS, ""
        else:
            status, reason = ExecutionStatus.EXITED, "command returned nonzero status"
        return ExecutionResult(
            status,
            argv,
            process.returncode,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
            time.monotonic() - started,
            truncated,
            reason,
            decision.to_dict() if decision else {},
        )

    @staticmethod
    def _kill_group(process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
        try:
            process.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    @classmethod
    def _collect(
        cls, process: subprocess.Popen[bytes], profile: SandboxProfile
    ) -> tuple[bytes, bytes, bool, bool]:
        selector = selectors.DefaultSelector()
        captured = {process.stdout: bytearray(), process.stderr: bytearray()}
        for stream in captured:
            assert stream is not None
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ)
        deadline = time.monotonic() + profile.timeout_seconds
        total, truncated, timed_out = 0, False, False
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                cls._kill_group(process)
                deadline = time.monotonic() + 0.25
            events = selector.select(max(0, min(remaining, 0.05)))
            for key, _ in events:
                data = os.read(key.fd, 65536)
                if not data:
                    selector.unregister(key.fileobj)
                    key.fileobj.close()
                    continue
                room = max(0, profile.output_bytes - total)
                keep = min(room, len(data))
                captured[key.fileobj].extend(data[:keep])
                total += keep
                truncated |= keep < len(data)
            if process.poll() is not None and not events:
                # Drain remaining pipe bytes before closing their descriptors.
                for key in list(selector.get_map().values()):
                    try:
                        data = os.read(key.fd, 65536)
                    except BlockingIOError:
                        continue
                    if not data:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                    else:
                        room = max(0, profile.output_bytes - total)
                        keep = min(room, len(data))
                        captured[key.fileobj].extend(data[:keep])
                        total += keep
                        truncated |= keep < len(data)
        process.wait()
        selector.close()
        return (
            bytes(captured[process.stdout]),
            bytes(captured[process.stderr]),
            timed_out,
            truncated,
        )

    @staticmethod
    def _bubblewrap(
        bwrap: str, command: tuple[str, ...], profile: SandboxProfile
    ) -> tuple[str, ...]:
        args = [
            bwrap,
            "--die-with-parent",
            "--new-session",
            "--unshare-pid",
            "--unshare-uts",
            "--as-pid-1",
        ]
        if not profile.network:
            args.append("--unshare-net")
        args.extend(["--ro-bind", "/usr", "/usr"])
        for runtime_path in ("/bin", "/lib", "/lib64", "/etc/alternatives"):
            if Path(runtime_path).exists():
                args.extend(["--ro-bind", runtime_path, runtime_path])
        args.extend(["--proc", "/proc", "--dev", "/dev"])
        if profile.workspace not in ("/", "/proc", "/dev"):
            args.extend(
                [
                    "--bind" if profile.workspace_write else "--ro-bind",
                    profile.workspace,
                    profile.workspace,
                ]
            )
        args.extend(["--chdir", profile.workspace])
        for grant in profile.filesystem:
            source = str(Path(grant.path).resolve())
            if grant.write:
                args.extend(["--bind", source, source])
            elif grant.read:
                args.extend(["--ro-bind", source, source])
        args.extend(["--", *command])
        return tuple(args)


def audit_json(result: ExecutionResult) -> str:
    """Serialize a stable machine-readable execution audit record."""
    return json.dumps(result.to_dict(), sort_keys=True)
