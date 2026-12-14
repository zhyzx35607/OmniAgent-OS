"""Policy-gated subprocess execution with bounded resources and trace records.

On Linux, bubblewrap isolation is enabled by default and fails closed when it
cannot be established. Only the granted executable, its runtime libraries,
explicit read-only roots, and the writable workspace are visible. Network
access is unshared. ``isolate=False`` is an explicit trusted-host opt-out.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .policy import CapabilityKind, Policy, PolicyRequest
from .records import ExecutionRecord

_MAX_TIMEOUT_SECONDS = 3600.0
_MAX_OUTPUT_BYTES = 16 * 1024 * 1024
_MAX_ARGUMENTS = 256
_MAX_ARGUMENT_BYTES = 64 * 1024
_MAX_ENVIRONMENT_VARIABLES = 128
_MAX_ENVIRONMENT_BYTES = 64 * 1024
_MAX_EXECUTABLE_BYTES = 64 * 1024 * 1024
_RUNTIME_EXECUTABLE = Path("/__omniagent__/runtime/executable")


def _bounded_positive_number(value: float, label: str, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{label} must be a finite positive number")
    try:
        number = float(value)
    except (OverflowError, ValueError) as error:
        raise ValueError(f"{label} must be a finite positive number") from error
    if not 0 < number <= maximum or number == float("inf") or number != number:
        raise ValueError(f"{label} must be a finite positive number no greater than {maximum}")
    return number


def _bounded_nonnegative_int(value: int, label: str, maximum: int) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"{label} must be an integer from 0 to {maximum}")
    return value


@dataclass(frozen=True)
class ProcessLimits:
    """Hard upper bounds applied to every invocation made by a runner."""

    timeout_seconds: float = 10.0
    output_bytes: int = 1_048_576
    max_environment_variables: int = 64
    max_environment_bytes: int = 32_768
    max_arguments: int = 128
    max_argument_bytes: int = 32_768

    def __post_init__(self) -> None:
        _bounded_positive_number(self.timeout_seconds, "timeout_seconds", _MAX_TIMEOUT_SECONDS)
        _bounded_nonnegative_int(self.output_bytes, "output_bytes", _MAX_OUTPUT_BYTES)
        _bounded_nonnegative_int(
            self.max_environment_variables,
            "max_environment_variables",
            _MAX_ENVIRONMENT_VARIABLES,
        )
        _bounded_nonnegative_int(
            self.max_environment_bytes, "max_environment_bytes", _MAX_ENVIRONMENT_BYTES
        )
        _bounded_nonnegative_int(self.max_arguments, "max_arguments", _MAX_ARGUMENTS)
        _bounded_nonnegative_int(
            self.max_argument_bytes, "max_argument_bytes", _MAX_ARGUMENT_BYTES
        )


_DEFAULT_PROCESS_LIMITS = ProcessLimits()


@dataclass(frozen=True)
class ProcessResult:
    """Immutable outcome suitable for storing alongside an agent run trace."""

    invocation_id: str
    executable: str
    argv: tuple[str, ...]
    cwd: str
    allowed: bool
    decision: Mapping[str, Any]
    started_at: float
    duration_seconds: float
    returncode: int | None
    timed_out: bool
    output_limited: bool
    output_bytes_seen: int
    output: bytes
    isolated: bool
    filesystem_decisions: Mapping[str, Any]
    execution_record: ExecutionRecord

    def __post_init__(self) -> None:
        object.__setattr__(self, "decision", _freeze_json(dict(self.decision)))
        object.__setattr__(
            self, "filesystem_decisions", _freeze_json(dict(self.filesystem_decisions))
        )

    @property
    def output_text(self) -> str:
        return self.output.decode("utf-8", errors="replace")

    def to_dict(self) -> dict[str, Any]:
        return {
            "invocation_id": self.invocation_id,
            "executable": self.executable,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "allowed": self.allowed,
            "decision": _thaw_json(self.decision),
            "started_at": self.started_at,
            "duration_seconds": self.duration_seconds,
            "returncode": self.returncode,
            "timed_out": self.timed_out,
            "output_limited": self.output_limited,
            "output_bytes_seen": self.output_bytes_seen,
            "output": self.output.decode("utf-8", errors="replace"),
            "output_base64": base64.b64encode(self.output).decode("ascii"),
            "isolated": self.isolated,
            "filesystem_decisions": _thaw_json(self.filesystem_decisions),
            "execution_record": self.execution_record.to_dict(),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False)


def _freeze_json(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


class SubprocessRunner:
    """Run policy-approved executables with hard time/output/environment bounds.

    A command capability is keyed by the resolved absolute executable path,
    which prevents a PATH change or symlink alias from silently changing the
    program covered by a grant.  The child receives only the explicitly
    provided environment variables whose names appear in ``env_allowlist``;
    the parent environment is never inherited.

    The workspace is mounted from the host only when its explicit filesystem
    policy grants allow reading; writes additionally require a write grant.
    Without read permission, the sandbox receives an empty private directory.
    """

    def __init__(
        self,
        policy: Policy,
        *,
        cwd_root: str | os.PathLike[str],
        env_allowlist: Sequence[str] = (),
        limits: ProcessLimits = _DEFAULT_PROCESS_LIMITS,
        isolate: bool = True,
        read_only_roots: Sequence[str | os.PathLike[str]] = (),
        filesystem_resource_root: str = "workspace",
    ) -> None:
        root = Path(cwd_root).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("cwd_root must be an existing directory")
        if root == Path("/"):
            raise ValueError("cwd_root cannot be the host filesystem root")
        runtime_root = _RUNTIME_EXECUTABLE.parent.parent
        if root == runtime_root or runtime_root in root.parents:
            raise ValueError("cwd_root cannot overlap the reserved runtime path")
        if not isinstance(policy, Policy):
            raise TypeError("policy must be a Policy")
        if (
            not isinstance(filesystem_resource_root, str)
            or not filesystem_resource_root
            or filesystem_resource_root == "*"
            or "\\" in filesystem_resource_root
            or ".." in Path(filesystem_resource_root).parts
        ):
            raise ValueError("filesystem_resource_root must be a non-wildcard resource root")
        for action in ("read", "write"):
            PolicyRequest(
                action=action,
                kind=CapabilityKind.FILESYSTEM,
                resource=filesystem_resource_root,
            )
        if not isinstance(env_allowlist, tuple | list | set | frozenset):
            raise ValueError("env_allowlist must be a finite collection of names")
        names = tuple(env_allowlist)
        if len(names) > _MAX_ENVIRONMENT_VARIABLES or any(
            not isinstance(name, str)
            or not name
            or "=" in name
            or "\x00" in name
            or len(name) > 256
            for name in names
        ):
            raise ValueError("env_allowlist contains an invalid or excessive name")
        if len(set(names)) != len(names):
            raise ValueError("env_allowlist names must be unique")
        if not isinstance(limits, ProcessLimits):
            raise TypeError("limits must be ProcessLimits")
        if type(isolate) is not bool:
            raise ValueError("isolate must be a boolean")
        if not isinstance(read_only_roots, tuple | list):
            raise ValueError("read_only_roots must be a finite sequence")
        roots: list[Path] = []
        if len(read_only_roots) > 64:
            raise ValueError("read_only_roots may contain at most 64 entries")
        for value in read_only_roots:
            path = Path(value).resolve(strict=True)
            if not path.is_dir():
                raise ValueError("read_only_roots entries must be directories")
            if path == Path("/"):
                raise ValueError("the filesystem root cannot be granted as a read-only root")
            if path == root:
                raise ValueError("cwd_root is writable and cannot also be a read-only root")
            if path == runtime_root or runtime_root in path.parents or path in runtime_root.parents:
                raise ValueError("read_only_roots cannot overlap the reserved runtime path")
            roots.append(path)
        if len(set(roots)) != len(roots):
            raise ValueError("read_only_roots must be unique")
        self.bwrap_path: str | None = None
        if isolate:
            if not sys.platform.startswith("linux"):
                raise RuntimeError("strict subprocess isolation requires Linux bubblewrap")
            for system_root in (Path("/usr"), Path("/etc"), Path("/proc"), Path("/dev")):
                if root == system_root or system_root in root.parents:
                    raise ValueError("cwd_root cannot overlap the sandbox runtime filesystem")
            bwrap_path = shutil.which("bwrap", path=os.defpath)
            if bwrap_path is None:
                raise RuntimeError(
                    "strict subprocess isolation requires bubblewrap; failing closed"
                )
            self.bwrap_path = str(Path(bwrap_path).resolve(strict=True))
        self.policy = policy
        self.cwd_root = root
        self.env_allowlist = frozenset(names)
        self.limits = limits
        self.isolate = isolate
        self.read_only_roots = tuple(sorted(roots, key=lambda item: (len(item.parts), str(item))))
        self.filesystem_resource_root = filesystem_resource_root

    @staticmethod
    def _append_parents(arguments: list[str], path: Path, existing: set[str]) -> None:
        """Create mountpoint parents in a minimal bubblewrap filesystem."""
        absolute = path.absolute()
        chain = list(reversed(absolute.parents)) + [absolute]
        for parent in chain:
            name = str(parent)
            if name not in existing:
                arguments.extend(("--dir", name))
                existing.add(name)

    def _isolated_command(
        self,
        executable: str,
        args: tuple[str, ...],
        cwd: Path,
        env: Mapping[str, str],
        *,
        workspace_read_allowed: bool,
        workspace_write_allowed: bool,
    ) -> tuple[list[str], tuple[int, ...]]:
        assert self.bwrap_path is not None
        command = [
            self.bwrap_path,
            "--die-with-parent",
            "--new-session",
            "--unshare-pid",
            "--unshare-net",
            "--unshare-uts",
            "--unshare-ipc",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
        ]
        existing = {"/", "/proc", "/dev"}
        passed_fds: list[int] = []

        def open_source(path: Path, *, readable: bool = False) -> int:
            flags = os.O_RDONLY if readable else getattr(os, "O_PATH", os.O_RDONLY)
            fd = os.open(path, flags | getattr(os, "O_CLOEXEC", 0))
            passed_fds.append(fd)
            return fd

        try:
            # Bind only loader/library directories, never the host's general
            # executable directories. O_PATH descriptors keep each source
            # stable even as the sandbox's minimal mount tree is assembled.
            for mount in ("/lib", "/lib64", "/usr/lib", "/usr/lib64", "/usr/local/lib"):
                source = Path(mount)
                if source.is_dir():
                    fd = open_source(source)
                    self._append_parents(command, source, existing)
                    command.extend(("--ro-bind-fd", str(fd), mount))
            # These directories are empty in the sandbox. A workspace beneath
            # /tmp is mounted below without exposing unrelated host temporaries.
            self._append_parents(command, Path("/tmp"), existing)
            self._append_parents(command, Path("/etc"), existing)
            for filename in ("passwd", "group", "nsswitch.conf", "ld.so.cache"):
                source = Path("/etc") / filename
                if source.is_file():
                    fd = open_source(source, readable=True)
                    self._append_parents(command, source.parent, existing)
                    command.extend(("--file", str(fd), str(source)))
                    existing.add(str(source))

            # Explicit data roots are read-only. Ancestor roots go first, then
            # the workspace, then nested read-only roots to preserve their
            # readonly mount over the writable workspace bind.
            for path in self.read_only_roots:
                if self.cwd_root in path.parents:
                    continue
                fd = open_source(path)
                self._append_parents(command, path, existing)
                command.extend(("--ro-bind-fd", str(fd), str(path)))
                existing.add(str(path))
            workspace_fd = open_source(self.cwd_root)
            self._append_parents(command, self.cwd_root, existing)
            if workspace_read_allowed and workspace_write_allowed:
                command.extend(("--bind-fd", str(workspace_fd), str(self.cwd_root)))
            elif workspace_read_allowed:
                command.extend(("--ro-bind-fd", str(workspace_fd), str(self.cwd_root)))
            else:
                os.close(workspace_fd)
                passed_fds.remove(workspace_fd)
                command.extend(("--tmpfs", str(self.cwd_root), "--remount-ro", str(self.cwd_root)))
            existing.add(str(self.cwd_root))
            for path in self.read_only_roots:
                if self.cwd_root in path.parents:
                    fd = open_source(path)
                    self._append_parents(command, path, existing)
                    command.extend(("--ro-bind-fd", str(fd), str(path)))
                    existing.add(str(path))

            executable_path = Path(executable)
            # Pin the exact executable inode before crossing into bubblewrap.
            # The canonical path already resolves symlinks; O_NOFOLLOW fails
            # closed if the final entry changes between resolution and open.
            executable_fd = os.open(
                executable_path,
                os.O_RDONLY
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NOFOLLOW", 0),
            )
            passed_fds.append(executable_fd)
            stat_result = os.fstat(executable_fd)
            if not stat.S_ISREG(stat_result.st_mode) or not stat_result.st_mode & 0o111:
                raise PermissionError(
                    "authorized executable changed or is not a regular executable"
                )
            if stat_result.st_size > _MAX_EXECUTABLE_BYTES:
                raise ValueError("executable exceeds the 64 MiB isolation limit")
            if os.pread(executable_fd, 2, 0) == b"#!":
                raise ValueError(
                    "direct script execution is disabled; grant its interpreter "
                    "and pass the script"
                )
            self._append_parents(command, _RUNTIME_EXECUTABLE.parent, existing)
            executable_mode = (stat.S_IMODE(stat_result.st_mode) & 0o555) | 0o500
            command.extend(
                (
                    "--perms",
                    format(executable_mode, "o"),
                    "--file",
                    str(executable_fd),
                    str(_RUNTIME_EXECUTABLE),
                    "--ro-bind-fd",
                    str(executable_fd),
                    str(_RUNTIME_EXECUTABLE),
                )
            )
            command.extend(("--chdir", str(cwd), "--clearenv"))
            for key, value in sorted(env.items()):
                command.extend(("--setenv", key, value))
            command.extend(
                (
                    "--argv0",
                    str(_RUNTIME_EXECUTABLE),
                    "--",
                    str(_RUNTIME_EXECUTABLE),
                    *args[1:],
                )
            )
            return command, tuple(passed_fds)
        except BaseException:
            for fd in passed_fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise

    @staticmethod
    def resolve_executable(
        command: str | os.PathLike[str], *, root: str | os.PathLike[str] | None = None
    ) -> str:
        """Return the canonical executable path used as a policy resource."""
        value = os.fspath(command)
        if not isinstance(value, str) or not value or "\x00" in value:
            raise ValueError("executable must be a non-empty path without NUL bytes")
        if os.path.isabs(value):
            candidate = Path(value)
        elif os.sep in value or (os.altsep is not None and os.altsep in value):
            if root is None:
                raise ValueError("relative executable paths require a root")
            candidate = Path(root) / value
        else:
            found = shutil.which(value, path=os.defpath)
            if found is None:
                raise FileNotFoundError(f"executable not found on the fixed system path: {value}")
            candidate = Path(found)
        resolved = candidate.resolve(strict=True)
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            raise PermissionError(f"executable is not a runnable file: {resolved}")
        return str(resolved)

    def _resolve_cwd(self, cwd: str | os.PathLike[str] | None) -> Path:
        if cwd is None:
            return self.cwd_root
        raw = Path(cwd)
        if ".." in raw.parts:
            raise PermissionError("cwd traversal is not allowed")
        candidate = raw if raw.is_absolute() else self.cwd_root / raw
        resolved = candidate.resolve(strict=True)
        try:
            resolved.relative_to(self.cwd_root)
        except ValueError as error:
            raise PermissionError("cwd escapes the configured root") from error
        if not resolved.is_dir():
            raise NotADirectoryError(resolved)
        return resolved

    def _validate_argv(self, argv: Sequence[str]) -> tuple[str, ...]:
        if isinstance(argv, str | bytes) or not isinstance(argv, Sequence):
            raise ValueError("argv must be a non-empty sequence of strings")
        values = tuple(argv)
        if not values or len(values) > self.limits.max_arguments:
            raise ValueError("argv must fit the configured argument-count limit")
        total = 0
        for index, item in enumerate(values):
            if not isinstance(item, str) or "\x00" in item or (index == 0 and not item):
                raise ValueError("argv entries must be strings without NUL bytes")
            total += len(os.fsencode(item))
        if total > self.limits.max_argument_bytes:
            raise ValueError("argv exceeds the configured argument-byte limit")
        return values

    def _validate_environment(self, env: Mapping[str, str] | None) -> dict[str, str]:
        if env is None:
            return {}
        if not isinstance(env, Mapping):
            raise ValueError("env must be a string mapping")
        if len(env) > min(self.limits.max_environment_variables, _MAX_ENVIRONMENT_VARIABLES):
            raise ValueError("env exceeds the configured variable-count limit")
        result: dict[str, str] = {}
        size = 0
        for key, value in env.items():
            if (
                not isinstance(key, str)
                or key not in self.env_allowlist
                or not key
                or "=" in key
                or "\x00" in key
                or not isinstance(value, str)
                or "\x00" in value
            ):
                raise PermissionError("env contains an invalid or unapproved variable")
            size += len(os.fsencode(key)) + len(os.fsencode(value))
            result[key] = value
        if size > self.limits.max_environment_bytes:
            raise ValueError("env exceeds the configured byte limit")
        return result

    @staticmethod
    def _decision_dict(decision: Any) -> dict[str, Any]:
        serializer = getattr(decision, "to_dict", None)
        if callable(serializer):
            value = serializer()
            if isinstance(value, dict):
                return value
        return {
            "allowed": bool(getattr(decision, "allowed", False)),
            "reason": str(getattr(decision, "reason", "")),
            "rule_id": getattr(decision, "rule_id", None),
            "policy_fingerprint": getattr(decision, "policy_fingerprint", ""),
        }

    @staticmethod
    def _kill_process_tree(process: subprocess.Popen[bytes]) -> None:
        """Kill the process group and Linux descendants, including detached children."""
        # A normal tool child and its descendants inherit the private session;
        # killpg is the atomic common case.  On Linux also snapshot descendants
        # before killing the leader so a child that called setsid is still found.
        descendants: set[int] = set()
        proc_root = Path("/proc")
        if proc_root.is_dir():
            parents: dict[int, int] = {}
            try:
                for entry in proc_root.iterdir():
                    if not entry.name.isdigit():
                        continue
                    try:
                        stat = (entry / "stat").read_text(encoding="ascii")
                        fields = stat[stat.rfind(")") + 2 :].split()
                        parents[int(entry.name)] = int(fields[1])
                    except (OSError, ValueError, IndexError):
                        continue
                frontier = [process.pid]
                while frontier:
                    parent = frontier.pop()
                    children = [pid for pid, ppid in parents.items() if ppid == parent]
                    descendants.update(children)
                    frontier.extend(children)
            except OSError:
                descendants.clear()
        for pid in sorted(descendants, reverse=True):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                continue
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        if process.poll() is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        timeout_seconds: float | None = None,
        output_limit_bytes: int | None = None,
        invocation_id: str = "",
    ) -> ProcessResult:
        """Evaluate a process grant, execute if allowed, and return an audit result."""
        args = self._validate_argv(argv)
        resolved_cwd = self._resolve_cwd(cwd)
        clean_env = self._validate_environment(env)
        timeout = self.limits.timeout_seconds
        if timeout_seconds is not None:
            timeout = _bounded_positive_number(
                timeout_seconds, "timeout_seconds", self.limits.timeout_seconds
            )
        output_limit = self.limits.output_bytes
        if output_limit_bytes is not None:
            output_limit = _bounded_nonnegative_int(
                output_limit_bytes, "output_limit_bytes", self.limits.output_bytes
            )
        if (
            not isinstance(invocation_id, str)
            or len(invocation_id) > 256
            or "\x00" in invocation_id
        ):
            raise ValueError("invocation_id must be a string of at most 256 characters")

        executable = self.resolve_executable(args[0], root=self.cwd_root)
        request = PolicyRequest(
            action="execute",
            kind=CapabilityKind.PROCESS,
            resource=executable,
            invocation_id=invocation_id,
        )
        decision = self.policy.evaluate(request)
        decision_data = self._decision_dict(decision)
        allowed = bool(getattr(decision, "allowed", False))
        filesystem_policy_decisions = {
            action: self.policy.evaluate(
                PolicyRequest(
                    action=action,
                    kind=CapabilityKind.FILESYSTEM,
                    resource=self.filesystem_resource_root,
                    invocation_id=invocation_id,
                )
            )
            for action in ("read", "write")
        }
        filesystem_decisions = {
            action: self._decision_dict(item)
            for action, item in filesystem_policy_decisions.items()
        }
        workspace_read_allowed = filesystem_policy_decisions["read"].allowed
        workspace_write_allowed = filesystem_policy_decisions["write"].allowed
        started_at = time.time()
        monotonic_start = time.monotonic()
        if not allowed:
            finished_at = time.time()
            record = ExecutionRecord(
                decision=decision,
                outcome="denied",
                started_at=started_at,
                finished_at=max(started_at, finished_at),
                details={
                    "executable": executable,
                    "isolated": self.isolate,
                    "workspace_read_allowed": workspace_read_allowed,
                    "workspace_write_allowed": workspace_write_allowed,
                },
            )
            return ProcessResult(
                invocation_id=invocation_id,
                executable=executable,
                argv=args,
                cwd=str(resolved_cwd),
                allowed=False,
                decision=decision_data,
                started_at=started_at,
                duration_seconds=0.0,
                returncode=None,
                timed_out=False,
                output_limited=False,
                output_bytes_seen=0,
                output=b"",
                isolated=self.isolate,
                filesystem_decisions=filesystem_decisions,
                execution_record=record,
            )

        if not self.isolate and not (workspace_read_allowed and workspace_write_allowed):
            finished_at = time.time()
            record = ExecutionRecord(
                decision=decision,
                outcome="failed",
                started_at=started_at,
                finished_at=max(started_at, finished_at),
                details={
                    "executable": executable,
                    "isolated": False,
                    "spawn_error": "unisolated execution requires workspace read and write grants",
                    "workspace_read_allowed": workspace_read_allowed,
                    "workspace_write_allowed": workspace_write_allowed,
                },
            )
            return ProcessResult(
                invocation_id=invocation_id,
                executable=executable,
                argv=args,
                cwd=str(resolved_cwd),
                allowed=True,
                decision=decision_data,
                started_at=started_at,
                duration_seconds=0.0,
                returncode=None,
                timed_out=False,
                output_limited=False,
                output_bytes_seen=0,
                output=b"",
                isolated=False,
                filesystem_decisions=filesystem_decisions,
                execution_record=record,
            )

        passed_fds: tuple[int, ...] = ()
        try:
            if self.isolate:
                child_args, passed_fds = self._isolated_command(
                    executable,
                    args,
                    resolved_cwd,
                    clean_env,
                    workspace_read_allowed=workspace_read_allowed,
                    workspace_write_allowed=workspace_write_allowed,
                )
            else:
                child_args = list(args)
            process = subprocess.Popen(
                child_args,
                executable=self.bwrap_path if self.isolate else executable,
                cwd=self.cwd_root if self.isolate else resolved_cwd,
                env=clean_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                shell=False,
                close_fds=True,
                pass_fds=passed_fds,
                start_new_session=(os.name == "posix"),
            )
        except (OSError, RuntimeError, ValueError) as error:
            finished_at = time.time()
            message = str(error)[:2048]
            record = ExecutionRecord(
                decision=decision,
                outcome="failed",
                started_at=started_at,
                finished_at=max(started_at, finished_at),
                details={
                    "executable": executable,
                    "isolated": self.isolate,
                    "workspace_read_allowed": workspace_read_allowed,
                    "workspace_write_allowed": workspace_write_allowed,
                    "spawn_error": message,
                },
            )
            return ProcessResult(
                invocation_id=invocation_id,
                executable=executable,
                argv=args,
                cwd=str(resolved_cwd),
                allowed=True,
                decision=decision_data,
                started_at=started_at,
                duration_seconds=max(0.0, time.monotonic() - monotonic_start),
                returncode=None,
                timed_out=False,
                output_limited=False,
                output_bytes_seen=0,
                output=b"",
                isolated=self.isolate,
                filesystem_decisions=filesystem_decisions,
                execution_record=record,
            )
        finally:
            for fd in passed_fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
        output_buffer = bytearray()
        output_seen = 0
        output_lock = threading.Lock()
        output_exceeded = threading.Event()

        def drain_output() -> None:
            nonlocal output_seen
            assert process.stdout is not None
            while True:
                chunk = process.stdout.read(65_536)
                if not chunk:
                    return
                with output_lock:
                    room = max(0, output_limit - len(output_buffer))
                    if room:
                        output_buffer.extend(chunk[:room])
                    output_seen += len(chunk)
                    if output_seen > output_limit:
                        output_exceeded.set()

        reader = threading.Thread(target=drain_output, name="omniagent-process-output", daemon=True)
        reader.start()
        deadline = monotonic_start + timeout
        timed_out = False
        while process.poll() is None:
            if output_exceeded.is_set():
                self._kill_process_tree(process)
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                self._kill_process_tree(process)
                break
            output_exceeded.wait(min(0.01, remaining))
        try:
            process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            self._kill_process_tree(process)
            process.wait()
        reader.join(timeout=1.0)
        if reader.is_alive() and process.stdout is not None:
            try:
                process.stdout.close()
            except OSError:
                pass
        with output_lock:
            captured = bytes(output_buffer)
            seen = output_seen
        finished_at = time.time()
        outcome = (
            "timed_out"
            if timed_out
            else "succeeded"
            if process.returncode == 0 and not output_exceeded.is_set()
            else "failed"
        )
        record = ExecutionRecord(
            decision=decision,
            outcome=outcome,
            started_at=started_at,
            finished_at=max(started_at, finished_at),
            details={
                "executable": executable,
                "isolated": self.isolate,
                "output_bytes_seen": seen,
                "output_limited": output_exceeded.is_set(),
                "returncode": process.returncode,
                "timed_out": timed_out,
                "workspace_read_allowed": workspace_read_allowed,
                "workspace_write_allowed": workspace_write_allowed,
            },
        )
        return ProcessResult(
            invocation_id=invocation_id,
            executable=executable,
            argv=args,
            cwd=str(resolved_cwd),
            allowed=True,
            decision=decision_data,
            started_at=started_at,
            duration_seconds=max(0.0, time.monotonic() - monotonic_start),
            returncode=process.returncode,
            timed_out=timed_out,
            output_limited=output_exceeded.is_set(),
            output_bytes_seen=seen,
            output=captured,
            isolated=self.isolate,
            filesystem_decisions=filesystem_decisions,
            execution_record=record,
        )
