"""Capability-scoped execution broker with deterministic append-only decisions."""

from __future__ import annotations

import json
import os
import selectors
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .model import (
    DecisionKind,
    DecisionRecord,
    ExecutionRequest,
    FilesystemCapability,
    Policy,
    ReasonCode,
    canonical_root,
    contained,
    normalize_destination,
)


@dataclass(frozen=True)
class ExecutionResult:
    run_id: str
    returncode: int | None
    stdout: str
    stderr: str
    cancelled: bool = False
    limited: bool = False


class LocalBackend:
    """Bubblewrap-isolated runner with deterministic env and output/deadline bounds."""

    def execute(self, request: ExecutionRequest, *, cancelled: threading.Event | None = None
                ) -> ExecutionResult:
        root = canonical_root(request.workspace)
        bwrap = shutil.which("bwrap")
        if bwrap is None:
            return ExecutionResult(request.run_id, 127, "", "bubblewrap is required for isolation")
        env = {"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"}
        command = _bubblewrap_command(bwrap, root, request.command)
        try:
            process = subprocess.Popen(
                command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
            )
        except OSError as exc:
            return ExecutionResult(request.run_id, 127, "", str(exc))
        assert process.stdout is not None and process.stderr is not None
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ, "stdout")
        selector.register(process.stderr, selectors.EVENT_READ, "stderr")
        output = {"stdout": bytearray(), "stderr": bytearray()}
        total = 0
        limited = False
        was_cancelled = False
        started = time.monotonic()
        termination_sent = False
        try:
            while selector.get_map() or process.poll() is None:
                if not termination_sent:
                    if cancelled is not None and cancelled.is_set():
                        was_cancelled = termination_sent = True
                        _terminate(process)
                    elif time.monotonic() - started >= request.limits.wall_seconds:
                        limited = termination_sent = True
                        _terminate(process)
                events = selector.select(0.02)
                for key, _ in events:
                    block = os.read(key.fd, 65536)
                    if not block:
                        selector.unregister(key.fileobj)
                        continue
                    remaining = request.limits.output_bytes - total
                    kept = min(len(block), max(0, remaining))
                    output[key.data].extend(block[:kept])
                    total += kept
                    if kept < len(block):
                        limited = True
                        if not termination_sent:
                            termination_sent = True
                            _terminate(process)
                if process.poll() is not None and not events:
                    continue
        finally:
            selector.close()
        process.wait()
        return ExecutionResult(
            request.run_id, process.returncode,
            bytes(output["stdout"]).decode("utf-8", "replace"),
            bytes(output["stderr"]).decode("utf-8", "replace"), was_cancelled, limited,
        )


def _terminate(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=0.15)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _bubblewrap_command(bwrap: str, root: Path, command: tuple[str, ...]) -> tuple[str, ...]:
    args = [bwrap, "--die-with-parent", "--new-session", "--unshare-pid", "--unshare-uts",
            "--unshare-net", "--as-pid-1", "--ro-bind", "/usr", "/usr"]
    runtime_paths = {"/bin", "/lib", "/lib64", "/etc/alternatives"}
    runtime_paths.update(str(Path(argument).absolute().parent)
                         for argument in command[:1] if Path(argument).is_absolute())
    for runtime_path in sorted(runtime_paths):
        if Path(runtime_path).exists():
            args.extend(("--ro-bind", runtime_path, runtime_path))
    args.extend(("--proc", "/proc", "--dev", "/dev"))
    if root not in (Path("/"), Path("/proc"), Path("/dev")):
        args.extend(("--bind", str(root), str(root)))
    args.extend(("--chdir", str(root), "--", *command))
    return tuple(args)


class SandboxBroker:
    """Evaluate explicit grants before invoking a local backend and retain each decision."""

    def __init__(self, policy: Policy, *, backend: LocalBackend | None = None,
                 decision_log: str | Path | None = None):
        self.policy = policy
        self.backend = backend or LocalBackend()
        self.decision_log = Path(decision_log) if decision_log else None
        self._records: list[DecisionRecord] = []
        self._lock = threading.Lock()

    @property
    def decisions(self) -> tuple[DecisionRecord, ...]:
        with self._lock:
            return tuple(self._records)

    def execute(self, request: ExecutionRequest, *, cancellation: threading.Event | None = None
                ) -> ExecutionResult:
        try:
            root = canonical_root(request.workspace)
        except (OSError, ValueError):
            self._record(request, DecisionKind.DENY, ReasonCode.PATH_ESCAPE,
                         "workspace is not an existing directory")
            return ExecutionResult(request.run_id, None, "", "")
        denied = self._authorize(request, root)
        if denied is not None:
            self._record(request, *denied)
            return ExecutionResult(request.run_id, None, "", "")
        if cancellation is not None and cancellation.is_set():
            self._record(request, DecisionKind.LIMIT, ReasonCode.CANCELLED,
                         "cancelled before launch")
            return ExecutionResult(request.run_id, None, "", "", cancelled=True)
        limits, ceiling = request.limits, self.policy.limits
        if (limits.wall_seconds > ceiling.wall_seconds or limits.cpu_seconds > ceiling.cpu_seconds
                or limits.memory_bytes > ceiling.memory_bytes
                or limits.output_bytes > ceiling.output_bytes
                or limits.process_count > ceiling.process_count):
            self._record(request, DecisionKind.LIMIT, ReasonCode.RESOURCE_LIMIT,
                         "requested resource ceiling exceeds policy")
            return ExecutionResult(request.run_id, None, "", "", limited=True)
        try:
            result = self.backend.execute(request, cancelled=cancellation)
        except (OSError, ValueError) as exc:
            result = ExecutionResult(request.run_id, 127, "", str(exc))
        if result.cancelled:
            self._record(request, DecisionKind.LIMIT, ReasonCode.CANCELLED, "execution cancelled")
        elif result.limited:
            self._record(request, DecisionKind.LIMIT, ReasonCode.RESOURCE_LIMIT,
                         "execution resource limit reached")
        elif result.returncode == 127:
            self._record(request, DecisionKind.DENY, ReasonCode.BACKEND_FAILURE,
                         "process launch failed")
        else:
            self._record(request, DecisionKind.ALLOW, ReasonCode.ALLOWED, "execution completed")
        return result

    def _authorize(self, request: ExecutionRequest, root: Path
                   ) -> tuple[DecisionKind, ReasonCode, str] | None:
        if not self.policy.processes:
            return DecisionKind.DENY, ReasonCode.NO_POLICY, "no process capability granted"
        executable = Path(request.command[0]).name
        if not any(Path(grant.executable).name == executable and
                   (not grant.args or request.command[1:] == grant.args)
                   for grant in self.policy.processes):
            return DecisionKind.DENY, ReasonCode.CAPABILITY_DENIED, "process capability denied"
        for requested in request.filesystem:
            try:
                path = contained(root, requested.path)
            except PermissionError:
                return (DecisionKind.DENY, ReasonCode.PATH_ESCAPE,
                        "filesystem path escapes workspace")
            if not any(_grant_contains(root, grant.path, path) and
                       (not requested.read or grant.read) and
                       (not requested.write or grant.write) for grant in self.policy.filesystem):
                return (DecisionKind.DENY, ReasonCode.CAPABILITY_DENIED,
                        "filesystem capability denied")
        for destination in request.network:
            try:
                scheme, host, port = normalize_destination(destination)
            except ValueError:
                return (DecisionKind.DENY, ReasonCode.NETWORK_DESTINATION_DENIED,
                        "invalid network destination")
            if not any(rule.scheme.lower() == scheme and
                       rule.host.lower().rstrip(".") == host and
                       (not rule.ports or port in rule.ports) for rule in self.policy.network):
                return (DecisionKind.DENY, ReasonCode.NETWORK_DESTINATION_DENIED,
                        "network destination denied")
        return None

    def _record(self, request: ExecutionRequest, kind: DecisionKind, reason: ReasonCode,
                detail: str) -> None:
        with self._lock:
            record = DecisionRecord(len(self._records), request.run_id, kind, reason, detail,
                                    {"command": list(request.command),
                                     "filesystem": [_stable_fs(item, request.workspace)
                                                    for item in request.filesystem],
                                     "network": list(request.network),
                                     "limits": {"wall_seconds": request.limits.wall_seconds,
                                                "cpu_seconds": request.limits.cpu_seconds,
                                                "memory_bytes": request.limits.memory_bytes,
                                                "output_bytes": request.limits.output_bytes,
                                                "process_count": request.limits.process_count}})
            self._records.append(record)
            if self.decision_log:
                self.decision_log.parent.mkdir(parents=True, exist_ok=True)
                with self.decision_log.open("a", encoding="utf-8") as output_file:
                    output_file.write(json.dumps(record.to_dict(), sort_keys=True,
                                                 separators=(",", ":")) + "\n")

    def decision_jsonl(self) -> str:
        return "".join(json.dumps(record.to_dict(), sort_keys=True, separators=(",", ":"))
                       + "\n" for record in self.decisions)


def _grant_contains(root: Path, grant_path: str, requested_path: Path) -> bool:
    try:
        return requested_path.is_relative_to(contained(root, grant_path))
    except PermissionError:
        return False


def _stable_fs(capability: FilesystemCapability, workspace: str) -> dict[str, object]:
    root = Path(workspace).resolve()
    try:
        path = contained(root, capability.path).relative_to(root).as_posix() or "."
    except PermissionError:
        path = "<outside>"
    return {"path": path, "read": capability.read, "write": capability.write}
