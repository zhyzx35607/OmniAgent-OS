"""Capability-scoped execution broker with deterministic append-only decisions."""

from __future__ import annotations

import json
import os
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
    Policy,
    ReasonCode,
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
    """Unprivileged local process runner with timeout, output, and cancellation bounds."""

    def execute(self, request: ExecutionRequest, *, cancelled: threading.Event | None = None
                ) -> ExecutionResult:
        env = {"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"}
        process = subprocess.Popen(
            request.command, cwd=request.workspace, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
        started = time.monotonic()
        was_cancelled = False
        while process.poll() is None:
            if cancelled is not None and cancelled.is_set():
                was_cancelled = True
                _terminate(process)
                break
            if time.monotonic() - started >= request.limits.wall_seconds:
                _terminate(process)
                break
            time.sleep(0.01)
        try:
            stdout, stderr = process.communicate(timeout=0.3)
        except subprocess.TimeoutExpired:
            _kill(process)
            stdout, stderr = process.communicate()
        limited = len(stdout) + len(stderr) > request.limits.output_bytes
        budget = request.limits.output_bytes
        stdout = stdout[:budget]
        stderr = stderr[:max(0, budget - len(stdout))]
        return ExecutionResult(request.run_id, process.returncode,
                               stdout.decode("utf-8", "replace"),
                               stderr.decode("utf-8", "replace"), was_cancelled, limited)


def _terminate(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=0.15)
    except subprocess.TimeoutExpired:
        _kill(process)


def _kill(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class SandboxBroker:
    def __init__(self, policy: Policy, *, backend: LocalBackend | None = None,
                 decision_log: str | Path | None = None):
        self.policy = policy
        self.backend = backend or LocalBackend()
        self.decision_log = Path(decision_log) if decision_log else None
        self._records: list[DecisionRecord] = []
        self._lock = threading.Lock()

    @property
    def decisions(self) -> tuple[DecisionRecord, ...]:
        return tuple(self._records)

    def execute(self, request: ExecutionRequest, *, cancellation: threading.Event | None = None
                ) -> ExecutionResult:
        root = Path(request.workspace).resolve()
        decision = self._authorize(request, root)
        if decision is not None:
            self._record(request, *decision)
            return ExecutionResult(request.run_id, None, "", "")
        if cancellation is not None and cancellation.is_set():
            self._record(request, DecisionKind.LIMIT, ReasonCode.CANCELLED,
                         "cancelled before launch")
            return ExecutionResult(request.run_id, None, "", "", cancelled=True)
        limits = request.limits
        ceiling = self.policy.limits
        if (limits.wall_seconds > ceiling.wall_seconds or limits.cpu_seconds > ceiling.cpu_seconds
                or limits.memory_bytes > ceiling.memory_bytes
                or limits.output_bytes > ceiling.output_bytes
                or limits.process_count > ceiling.process_count):
            self._record(request, DecisionKind.LIMIT, ReasonCode.RESOURCE_LIMIT,
                         "requested resource ceiling exceeds policy")
            return ExecutionResult(request.run_id, None, "", "", limited=True)
        result = self.backend.execute(request, cancelled=cancellation)
        if result.cancelled:
            self._record(request, DecisionKind.LIMIT, ReasonCode.CANCELLED,
                         "execution cancelled")
        elif result.limited:
            self._record(request, DecisionKind.LIMIT, ReasonCode.RESOURCE_LIMIT,
                         "output byte limit exceeded")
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
            if not any(contained(root, grant.path) == path and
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
            if not any(rule.scheme == scheme and rule.host.lower().rstrip(".") == host and
                       (not rule.ports or port in rule.ports) for rule in self.policy.network):
                return (DecisionKind.DENY, ReasonCode.NETWORK_DESTINATION_DENIED,
                        "network destination denied")
        return None

    def _record(self, request: ExecutionRequest, kind: DecisionKind, reason: ReasonCode,
                detail: str) -> None:
        with self._lock:
            record = DecisionRecord(len(self._records), request.run_id, kind, reason, detail,
                                    {"command": list(request.command),
                                     "filesystem": [vars(item) for item in request.filesystem],
                                     "network": list(request.network),
                                     "limits": vars(request.limits)})
            self._records.append(record)
            if self.decision_log:
                self.decision_log.parent.mkdir(parents=True, exist_ok=True)
                with self.decision_log.open("a", encoding="utf-8") as output:
                    output.write(json.dumps(record.to_dict(), sort_keys=True,
                                            separators=(",", ":")) + "\n")

    def decision_jsonl(self) -> str:
        return "".join(json.dumps(record.to_dict(), sort_keys=True, separators=(",", ":"))
                       + "\n" for record in self.decisions)
