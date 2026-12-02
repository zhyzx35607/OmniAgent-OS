"""Resource-bounded subprocess execution.

Linux filesystem isolation uses bubblewrap when installed. It is deliberately
fail-closed: a profile requesting restricted filesystem access cannot silently
fall back to an unrestricted host process.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import selectors
import shutil
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from ..policy import FilesystemCapability, NetworkCapability, Policy, ResourceRequest, evaluate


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
    termination_reason: str = ""
    resource_usage: dict[str, float | int | bool] = field(default_factory=dict)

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


class FailureCode(StrEnum):
    POLICY_DENIED = "policy_denied"
    INVALID_REQUEST = "invalid_request"
    LAUNCH_FAILURE = "launch_failure"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    OUTPUT_LIMIT = "output_limit"
    EXITED = "exited"


@dataclass(frozen=True)
class SandboxPolicy:
    """Capabilities and resource ceilings for a local execution request."""

    allowed_paths: tuple[FilesystemGrant, ...] = ()
    environment: tuple[str, ...] = ("PATH", "LANG", "LC_ALL", "TZ")
    allow_subprocess: bool = False
    wall_clock_seconds: float = 5.0
    output_bytes: int = 65536
    allowed_executables: tuple[str, ...] = ()
    allowed_network: tuple[NetworkCapability, ...] = ()
    memory_bytes: int = 0
    cpu_seconds: int = 0
    version: int = 1

    def __post_init__(self) -> None:
        if self.version != 1:
            raise ValueError("unsupported sandbox policy version")
        if self.wall_clock_seconds <= 0 or self.output_bytes < 0:
            raise ValueError("deadline must be positive and output_bytes nonnegative")
        if self.memory_bytes < 0 or self.cpu_seconds < 0:
            raise ValueError("resource limits must be nonnegative")
        if any(not Path(path).is_absolute() for path in self.allowed_executables):
            raise ValueError("allowed executable paths must be absolute")
        if (not math.isfinite(self.wall_clock_seconds) or self.wall_clock_seconds <= 0
                or not math.isfinite(self.output_bytes)):
            raise ValueError("resource limits must be finite")
        if len(set(self.environment)) != len(self.environment) or any(
            not key or "=" in key for key in self.environment
        ):
            raise ValueError("environment must contain unique variable names")
        for grant in self.allowed_paths:
            if (not Path(grant.path).is_absolute() or not (grant.read or grant.write)):
                raise ValueError("allowed paths must be absolute")
        for grant in self.allowed_network:
            if (not grant.host or any(not isinstance(port, int) or not 1 <= port <= 65535
                                      for port in grant.ports)):
                raise ValueError("invalid network destination capability")

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> SandboxPolicy:
        allowed = {"version", "allowed_paths", "environment", "allow_subprocess",
                   "wall_clock_seconds", "output_bytes", "allowed_executables",
                   "allowed_network", "memory_bytes", "cpu_seconds"}
        if set(data) - allowed or data.get("version") != 1:
            raise ValueError("unsupported or invalid sandbox policy document")
        paths = data.get("allowed_paths", [])
        if not isinstance(paths, list) or not all(isinstance(item, dict) for item in paths):
            raise ValueError("allowed_paths must be an array of grants")
        try:
            grants = tuple(FilesystemGrant(**item) for item in paths)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid filesystem grant") from exc
        environment = data.get("environment", [])
        if not isinstance(environment, list) or not all(
            isinstance(key, str) for key in environment
        ):
            raise ValueError("environment must be an array of names")
        allow_subprocess = data.get("allow_subprocess", False)
        if not isinstance(allow_subprocess, bool):
            raise ValueError("allow_subprocess must be boolean")
        executables = data.get("allowed_executables", [])
        if not isinstance(executables, list) or not all(isinstance(x, str) for x in executables):
            raise ValueError("allowed_executables must be an array of absolute paths")
        network = data.get("allowed_network", [])
        if not isinstance(network, list):
            raise ValueError("allowed_network must be an array")
        network_caps = tuple(NetworkCapability(item["host"], tuple(item.get("ports", [])))
                             for item in network if isinstance(item, dict))
        if len(network_caps) != len(network):
            raise ValueError("invalid network capability")
        return cls(grants, tuple(environment), allow_subprocess,
                   float(data.get("wall_clock_seconds", 5.0)),
                   int(data.get("output_bytes", 65536)), tuple(executables), network_caps,
                   int(data.get("memory_bytes", 0)), int(data.get("cpu_seconds", 0)), 1)


class FilesystemAccessGuard:
    """Resolve requested paths against a workspace and reject escape paths."""

    def __init__(self, workspace: str | Path):
        self.workspace = Path(workspace).resolve()

    def resolve(self, path: str | Path) -> Path:
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.workspace / candidate
        resolved = candidate.resolve()
        try:
            resolved.relative_to(self.workspace)
        except ValueError as exc:
            raise PermissionError("path outside workspace") from exc
        return resolved


@dataclass(frozen=True)
class ExecutionRequest:
    """A single executable request, bounded by a :class:`SandboxPolicy`."""

    command: tuple[str, ...]
    workspace: str
    environment: tuple[tuple[str, str], ...] = ()
    requested_paths: tuple[FilesystemGrant, ...] = ()
    run_id: str = "sandbox-run"
    network: tuple[NetworkCapability, ...] = ()

    def __post_init__(self) -> None:
        if not self.command or any(not isinstance(arg, str) for arg in self.command):
            raise ValueError("command must contain at least one string")
        if len(dict(self.environment)) != len(self.environment):
            raise ValueError("environment contains duplicate keys")
        if any(not key or "=" in key or "\x00" in key or "\x00" in value
               for key, value in self.environment):
            raise ValueError("invalid environment entry")
        if not self.workspace or "\x00" in self.workspace or "\x00" in self.run_id:
            raise ValueError("workspace and run_id must be nonempty and contain no NUL")


@dataclass(frozen=True)
class ExecutionReceipt:
    run_id: str
    status: ExecutionStatus
    failure_code: FailureCode | None
    policy_decision: dict[str, object]
    resource_usage: dict[str, float | int | bool]
    exit_status: int | None
    stdout: str = ""
    stderr: str = ""
    output_truncated: bool = False
    reason: str = ""
    termination_reason: str = ""
    audit_events: tuple[dict[str, object], ...] = ()

    def to_dict(self) -> dict[str, object]:
        result = asdict(self)
        result["status"] = self.status.value
        result["failure_code"] = self.failure_code.value if self.failure_code else None
        return result


class ExecutionBackend(Protocol):
    def execute(
        self,
        request: ExecutionRequest,
        policy: SandboxPolicy,
        *,
        cancellation: object | None = None,
    ) -> ExecutionReceipt: ...


class LocalExecutionBackend:
    """Capability-bounded local subprocess backend with auditable receipts.

    Filesystem grants are enforced by bubblewrap. Launch fails closed when
    that OS isolation mechanism is unavailable.
    """

    def execute(
        self,
        request: ExecutionRequest,
        policy: SandboxPolicy,
        *,
        cancellation: object | None = None,
    ) -> ExecutionReceipt:
        started = time.monotonic()
        correlation_id = request.run_id or str(uuid.uuid4())
        guard = FilesystemAccessGuard(request.workspace)
        workspace = guard.workspace
        requested_env = dict(request.environment)
        events: list[dict[str, object]] = []
        def receipt(status, code, decision, exit_status=None, **kwargs):
            reason = kwargs.pop("reason", "")
            usage = kwargs.pop("resource_usage", None) or {
                "wall_seconds": time.monotonic() - started,
                "output_bytes": len(kwargs.get("stdout", "").encode())
                + len(kwargs.get("stderr", "").encode()),
                "output_truncated": kwargs.get("output_truncated", False),
            }
            return ExecutionReceipt(
                request.run_id,
                status,
                code,
                decision,
                usage,
                exit_status,
                reason=reason,
                termination_reason=reason,
                audit_events=tuple(events + [{"event": "process_outcome",
                                              "run_id": correlation_id,
                                              "status": status.value,
                                              "exit_status": exit_status,
                                              "termination_reason": reason}]),
                **kwargs,
            )

        if not policy.allow_subprocess:
            events.append({"event": "policy_decision", "run_id": correlation_id,
                           "allowed": False, "reason": "subprocess capability denied"})
            return receipt(ExecutionStatus.POLICY_DENIED, FailureCode.POLICY_DENIED,
                           {"allowed": False, "reason": "subprocess capability denied"},
                           reason="subprocess capability denied")
        if any(key not in policy.environment for key in requested_env):
            events.append({"event": "policy_decision", "run_id": correlation_id,
                           "allowed": False, "reason": "environment variable denied"})
            return receipt(ExecutionStatus.POLICY_DENIED, FailureCode.POLICY_DENIED,
                           {"allowed": False, "reason": "environment variable denied"},
                           reason="environment variable denied")
        executable = shutil.which(request.command[0]) or request.command[0]
        if policy.allowed_executables and str(Path(executable).resolve()) not in {
            str(Path(path).resolve()) for path in policy.allowed_executables
        }:
            events.append({"event": "policy_decision", "run_id": correlation_id,
                           "allowed": False, "reason": "executable capability denied"})
            return receipt(ExecutionStatus.POLICY_DENIED, FailureCode.POLICY_DENIED,
                           {"allowed": False, "executable": executable,
                            "reason": "executable capability denied"},
                           reason="executable capability denied")
        for destination in request.network:
            if not any(destination.host.lower() == grant.host.lower()
                       and (not grant.ports or set(destination.ports).issubset(grant.ports))
                       for grant in policy.allowed_network):
                events.append({"event": "policy_decision", "run_id": correlation_id,
                               "allowed": False, "reason": "network destination denied",
                               "host": destination.host})
                return receipt(ExecutionStatus.POLICY_DENIED, FailureCode.POLICY_DENIED,
                               {"allowed": False, "host": destination.host,
                                "reason": "network destination denied"},
                               reason="network destination denied")
        grants = policy.allowed_paths
        requests = request.requested_paths
        for requested in requests:
            try:
                target = guard.resolve(requested.path)
            except (ValueError, PermissionError):
                return receipt(ExecutionStatus.POLICY_DENIED, FailureCode.POLICY_DENIED,
                               {"allowed": False, "path": requested.path,
                                "reason": "path outside workspace"},
                               reason="path outside workspace")
            if not any(target == guard.resolve(grant.path)
                       and (not requested.read or grant.read)
                       and (not requested.write or grant.write) for grant in grants):
                return receipt(ExecutionStatus.POLICY_DENIED, FailureCode.POLICY_DENIED,
                               {"allowed": False, "path": requested.path,
                                "reason": "path capability denied"},
                               reason="path capability denied")
        events.append({"event": "policy_decision", "run_id": correlation_id,
                       "allowed": True, "executable": executable,
                       "paths": [p.path for p in requests],
                       "network": [n.host for n in request.network]})
        # An empty mapping is intentional: host variables are never inherited.
        env = {key: value for key, value in request.environment if key in policy.environment}
        bwrap = shutil.which("bwrap")
        if not bwrap:
            return receipt(
                ExecutionStatus.LAUNCH_FAILURE,
                FailureCode.LAUNCH_FAILURE,
                {"allowed": True, "reason": "filesystem isolation unavailable"},
                reason="required filesystem isolation unavailable (install bubblewrap)",
            )
        effective = SandboxProfile(
            str(workspace),
            filesystem=tuple(grants),
            environment=policy.environment,
            timeout_seconds=policy.wall_clock_seconds,
            output_bytes=policy.output_bytes,
            memory_bytes=policy.memory_bytes,
            cpu_seconds=policy.cpu_seconds,
            require_isolation=True,
        )
        actual_command = SubprocessExecutor._bubblewrap(bwrap, request.command, effective)
        try:
            process = _ResourcePopen(actual_command, cwd=workspace, env=env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, start_new_session=True)
        except (OSError, ValueError) as exc:
            return receipt(ExecutionStatus.LAUNCH_FAILURE, FailureCode.LAUNCH_FAILURE,
                           {"allowed": True}, reason=str(exc))
        usage = _ProcessUsage(process)
        stdout, stderr, timed_out, truncated, cancelled, output_limited = self._collect(
            process, effective, cancellation
        )
        measured = usage.finish()
        out = stdout.decode("utf-8", errors="replace")
        err = stderr.decode("utf-8", errors="replace")
        if timed_out:
            status, code, reason = (
                ExecutionStatus.TIMEOUT,
                FailureCode.TIMEOUT,
                "wall-clock deadline exceeded; process group terminated",
            )
        elif cancelled:
            status, code, reason = (
                ExecutionStatus.EXITED,
                FailureCode.CANCELLED,
                "execution cancelled; process group terminated",
            )
        elif output_limited:
            status, code, reason = (
                ExecutionStatus.RESOURCE_EXHAUSTED,
                FailureCode.OUTPUT_LIMIT,
                "output limit exceeded",
            )
        elif process.returncode == 0:
            status, code, reason = ExecutionStatus.SUCCESS, None, ""
        else:
            status, code, reason = (
                ExecutionStatus.EXITED,
                FailureCode.EXITED,
                "command returned nonzero status",
            )
        measured.update(_output_usage(stdout, stderr))
        memory_exceeded = (policy.memory_bytes
                           and measured.get("memory_bytes", 0) > policy.memory_bytes)
        cpu_exceeded = (policy.cpu_seconds
                        and measured.get("cpu_ns", 0) > policy.cpu_seconds * 1_000_000_000)
        if memory_exceeded or cpu_exceeded:
            status, code, reason = (ExecutionStatus.RESOURCE_EXHAUSTED,
                                    FailureCode.OUTPUT_LIMIT, "resource limit exceeded")
        if timed_out or output_limited or status == ExecutionStatus.RESOURCE_EXHAUSTED:
            events.append({"event": "resource_limit_violation", "run_id": correlation_id,
                           "limit": "wall_clock" if timed_out else
                           "output_bytes" if output_limited else "process_resource"})
        return receipt(status, code, {"allowed": True, "paths": [p.path for p in requests],
                                      "environment": sorted(requested_env)},
                       process.returncode, stdout=out, stderr=err,
                       output_truncated=truncated, reason=reason, resource_usage=measured)

    async def execute_async(
        self,
        request: ExecutionRequest,
        policy: SandboxPolicy,
        *,
        cancellation: object | None = None,
    ) -> ExecutionReceipt:
        """Execute without blocking an asyncio event loop."""
        cancelled = threading.Event()
        worker = asyncio.create_task(asyncio.to_thread(
            self.execute, request, policy, cancellation=cancelled
        ))
        try:
            if cancellation is None:
                return await worker
            while not worker.done():
                if getattr(cancellation, "is_set", lambda: False)():
                    cancelled.set()
                await asyncio.sleep(0.01)
            return await worker
        except asyncio.CancelledError:
            cancelled.set()
            # Allow the collector to terminate and reap the process group.
            try:
                await asyncio.shield(worker)
            except Exception:
                pass
            raise

    @classmethod
    def _collect(cls, process, profile, cancellation=None):
        selector = selectors.DefaultSelector()
        captured = {process.stdout: bytearray(), process.stderr: bytearray()}
        for stream in captured:
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ)
        deadline = time.monotonic() + profile.timeout_seconds
        total = 0
        truncated = timed_out = cancelled = output_limited = False
        while selector.get_map():
            if cancellation is not None and getattr(cancellation, "is_set", lambda: False)():
                cancelled = True
                cls._kill_group(process)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                cls._kill_group(process)
                for stream in tuple(captured):
                    if stream in selector.get_map():
                        selector.unregister(stream)
                        stream.close()
                break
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
                if keep < len(data):
                    output_limited = True
                    cls._kill_group(process)
                    for stream in tuple(captured):
                        if stream in selector.get_map():
                            selector.unregister(stream)
                            stream.close()
                    break
            if output_limited:
                break
            if process.poll() is not None and not events:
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
                        if keep < len(data):
                            output_limited = True
                            cls._kill_group(process)
                            break
                if output_limited:
                    break
        process.wait()
        selector.close()
        cls._last_cancelled = cancelled
        return (
            bytes(captured[process.stdout]),
            bytes(captured[process.stderr]),
            timed_out,
            truncated,
            cancelled,
            output_limited,
        )

    @staticmethod
    def _kill_group(process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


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
            process = _ResourcePopen(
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
        measured_usage = _ProcessUsage(process)
        stdout, stderr, timed_out, truncated, output_limited = self._collect(process, profile)
        measured = measured_usage.finish()
        if timed_out:
            status = ExecutionStatus.TIMEOUT
            reason = "wall-clock deadline exceeded; process group terminated"
        elif output_limited:
            status, reason = ExecutionStatus.RESOURCE_EXHAUSTED, "output limit exceeded"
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
            reason,
            {**measured, **_output_usage(stdout, stderr), "output_truncated": truncated},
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
    ) -> tuple[bytes, bytes, bool, bool, bool]:
        selector = selectors.DefaultSelector()
        captured = {process.stdout: bytearray(), process.stderr: bytearray()}
        for stream in captured:
            assert stream is not None
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ)
        deadline = time.monotonic() + profile.timeout_seconds
        total, truncated, timed_out, output_limited = 0, False, False, False
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                cls._kill_group(process)
                break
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
                if keep < len(data):
                    output_limited = True
                    cls._kill_group(process)
                    break
            if output_limited:
                break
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
                        if keep < len(data):
                            output_limited = True
                            cls._kill_group(process)
                            break
                if output_limited:
                    break
        process.wait()
        selector.close()
        return (
            bytes(captured[process.stdout]),
            bytes(captured[process.stderr]),
            timed_out,
            truncated,
            output_limited,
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


class _ProcessUsage:
    """Attribute CPU and peak RSS to one direct child, even during concurrent runs."""

    def __init__(self, process: subprocess.Popen[bytes]):
        self.process = process
        self._usage = None

    def finish(self) -> dict[str, int]:
        self._usage = self.process._resource_usage
        cpu_ns = max(0, int((self._usage.ru_utime + self._usage.ru_stime) * 1_000_000_000))
        peak_kib = max(0, self._usage.ru_maxrss)
        return {"cpu_ns": cpu_ns, "memory_bytes": peak_kib * 1024, "subprocess_count": 1}


class _ResourcePopen(subprocess.Popen[bytes]):
    """Popen variant that records wait4 usage while preserving normal wait semantics."""

    def __init__(self, *args, **kwargs):
        self._resource_usage = None
        super().__init__(*args, **kwargs)

    def _try_wait(self, wait_flags):
        pid, status, usage = os.wait4(self.pid, wait_flags)
        if pid == self.pid:
            self._resource_usage = usage
        return pid, status

    def _internal_poll(self, _deadstate=None):
        if self.returncode is not None:
            return self.returncode
        if self._waitpid_lock.acquire(False):
            try:
                if self.returncode is not None:
                    return self.returncode
                try:
                    pid, status = self._try_wait(os.WNOHANG)
                except ChildProcessError:
                    return _deadstate
                if pid == self.pid:
                    self._handle_exitstatus(status)
            finally:
                self._waitpid_lock.release()
        return self.returncode


def _output_usage(stdout: bytes, stderr: bytes):
    return {
        "output_bytes": len(stdout) + len(stderr),
    }
