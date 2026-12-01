"""Typed syscall mediation models and a bounded policy evaluator."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any

VERSION = 1
MAX_DOCUMENT_BYTES = 1_048_576
MAX_ARGUMENT_BYTES = 65_536
_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class Outcome(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    CONSTRAINED_ALLOW = "constrained_allow"


@dataclass(frozen=True)
class Request:
    version: int
    run_id: str
    operation: str
    path: str | None = None
    access: str | None = None
    arguments: tuple[str, ...] = ()
    resources: dict[str, float] | None = None

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> Request:
        if not isinstance(value, dict) or set(value) - {
            "version",
            "run_id",
            "operation",
            "path",
            "access",
            "arguments",
            "resources",
        }:
            raise ValueError("invalid request fields")
        version, run_id, operation = (
            value.get("version"),
            value.get("run_id"),
            value.get("operation"),
        )
        if (
            not isinstance(version, int)
            or isinstance(version, bool)
            or version != VERSION
            or not isinstance(run_id, str)
            or not _RUN_ID.fullmatch(run_id)
        ):
            raise ValueError("unsupported version or invalid run_id")
        if operation not in ("read", "write", "execute", "spawn", "signal", "wait"):
            raise ValueError("unsupported syscall operation")
        path, access = value.get("path"), value.get("access")
        if path is not None and (not isinstance(path, str) or "\x00" in path):
            raise ValueError("invalid path")
        if access is not None and access not in ("read", "write"):
            raise ValueError("invalid access")
        arguments = value.get("arguments", [])
        if (
            not isinstance(arguments, list)
            or len(arguments) > 256
            or not all(isinstance(arg, str) and "\x00" not in arg for arg in arguments)
        ):
            raise ValueError("invalid arguments")
        if sum(len(arg.encode("utf-8")) for arg in arguments) > MAX_ARGUMENT_BYTES:
            raise ValueError("arguments exceed size limit")
        resources = value.get("resources", {})
        if not isinstance(resources, dict) or set(resources) - {
            "cpu",
            "memory_mb",
            "timeout",
            "output_bytes",
        }:
            raise ValueError("invalid resource request")
        for amount in resources.values():
            if (
                not isinstance(amount, (int, float))
                or isinstance(amount, bool)
                or not math.isfinite(amount)
                or amount < 0
            ):
                raise ValueError("resource values must be finite and nonnegative")
        if operation in ("read", "write") and path is None:
            raise ValueError("filesystem operations require path")
        if operation not in ("read", "write") and path is not None:
            raise ValueError("process operations cannot include path")
        return cls(version, run_id, operation, path, access, tuple(arguments), resources)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "run_id": self.run_id,
            "operation": self.operation,
            "path": self.path,
            "access": self.access,
            "arguments": list(self.arguments),
            "resources": self.resources or {},
        }


@dataclass(frozen=True)
class SyscallPolicy:
    version: int
    filesystem: tuple[dict[str, Any], ...]
    process: tuple[str, ...]
    limits: dict[str, float]
    max_rules: int = 256

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> SyscallPolicy:
        if not isinstance(value, dict) or set(value) - {
            "version",
            "filesystem",
            "process",
            "limits",
            "max_rules",
        }:
            raise ValueError("invalid policy fields")
        if (
            not isinstance(value.get("version"), int)
            or isinstance(value.get("version"), bool)
            or value.get("version") != VERSION
        ):
            raise ValueError("unsupported policy version")
        fs, process, limits = (
            value.get("filesystem", []),
            value.get("process", []),
            value.get("limits", {}),
        )
        max_rules = value.get("max_rules", 256)
        if (
            not isinstance(max_rules, int)
            or isinstance(max_rules, bool)
            or not 1 <= max_rules <= 4096
        ):
            raise ValueError("max_rules must be between 1 and 4096")
        if (
            not isinstance(fs, list)
            or not isinstance(process, list)
            or not all(
                isinstance(x, str) and x in ("execute", "spawn", "signal", "wait") for x in process
            )
            or not isinstance(limits, dict)
        ):
            raise ValueError("invalid policy rules")
        if len(fs) + len(process) > max_rules:
            raise ValueError("policy exceeds rule limit")
        rules = []
        for rule in fs:
            if not isinstance(rule, dict) or set(rule) - {"path", "access", "effect", "reason"}:
                raise ValueError("invalid filesystem rule")
            path, access, effect = rule.get("path"), rule.get("access"), rule.get("effect", "allow")
            if (
                not isinstance(path, str)
                or not path.startswith("/")
                or _canonical_path(path) != path
            ):
                raise ValueError("filesystem rule path must be absolute and traversal-free")
            if access not in ("read", "write") or effect not in (
                "allow",
                "deny",
                "constrained_allow",
            ):
                raise ValueError("invalid filesystem rule effect or access")
            _validate_reason(rule.get("reason", ""))
            rules.append(
                {
                    "path": os.path.normpath(path),
                    "access": access,
                    "effect": effect,
                    "reason": rule.get("reason", ""),
                }
            )
        if any(
            key not in ("cpu", "memory_mb", "timeout", "output_bytes")
            or not isinstance(amount, (int, float))
            or isinstance(amount, bool)
            or not math.isfinite(amount)
            or amount < 0
            for key, amount in limits.items()
        ):
            raise ValueError("resource limits must be known finite nonnegative values")
        return cls(VERSION, tuple(rules), tuple(process), dict(limits), max_rules)

    @classmethod
    def loads(cls, data: str | bytes) -> SyscallPolicy:
        raw = data.encode() if isinstance(data, str) else data
        if len(raw) > MAX_DOCUMENT_BYTES:
            raise ValueError("policy exceeds size limit")
        parsed = json.loads(raw)
        return cls.from_dict(parsed)


def _validate_reason(value: Any) -> None:
    if not isinstance(value, str) or len(value) > 512:
        raise ValueError("rule reason must be a string of at most 512 characters")


@dataclass(frozen=True)
class Decision:
    version: int
    run_id: str
    outcome: Outcome
    allowed: bool
    rule: str
    reason: str
    request_digest: str

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["outcome"] = self.outcome.value
        return result


def _canonical_path(path: str) -> str:
    # Require an absolute, lexically normalized path. Resolving filesystem symlinks
    # belongs to the executor, but '..' can never be treated as an in-scope child.
    if not path.startswith("/") or "\x00" in path:
        return ""
    normalized = os.path.normpath(path)
    if normalized != path or ".." in PurePosixPath(path).parts:
        return ""
    return normalized


def evaluate(policy: SyscallPolicy, request: Request) -> Decision:
    """Deny precedence, deterministic path matching, and fail-closed resource limits."""
    canonical = json.dumps(
        request.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    applicable = []
    if request.operation in ("read", "write"):
        path = _canonical_path(request.path or "")
        access = request.access or request.operation
        if not path:
            return Decision(
                VERSION,
                request.run_id,
                Outcome.DENY,
                False,
                "path-validation",
                "path is not canonical",
                digest,
            )
        for index, rule in enumerate(policy.filesystem):
            root = rule["path"]
            if access == rule["access"] and (
                path == root or path.startswith(root.rstrip("/") + "/")
            ):
                applicable.append((rule["effect"] == "deny", index, rule))
        matching = [x for x in applicable if x[0]] or applicable
        if not matching:
            return Decision(
                VERSION,
                request.run_id,
                Outcome.DENY,
                False,
                "default-deny",
                "no filesystem rule matched",
                digest,
            )
        _, index, rule = min(
            matching,
            key=lambda x: (-len(PurePosixPath(x[2]["path"]).parts), x[1]),
        )
        allowed = rule["effect"] != "deny"
        return Decision(
            VERSION,
            request.run_id,
            Outcome(rule["effect"]),
            allowed,
            f"filesystem[{index}]",
            rule["reason"] or rule["effect"],
            digest,
        )
    if request.operation not in policy.process:
        return Decision(
            VERSION,
            request.run_id,
            Outcome.DENY,
            False,
            "process-default-deny",
            "process operation is not enabled",
            digest,
        )
    over = sorted(
        key
        for key, amount in (request.resources or {}).items()
        if key in policy.limits and amount > policy.limits[key]
    )
    if any(key not in policy.limits for key in (request.resources or {})) or over:
        return Decision(
            VERSION,
            request.run_id,
            Outcome.DENY,
            False,
            "resource-limit",
            "resource request exceeds or lacks a configured limit",
            digest,
        )
    constrained = bool(request.resources or request.arguments)
    return Decision(
        VERSION,
        request.run_id,
        Outcome.CONSTRAINED_ALLOW if constrained else Outcome.ALLOW,
        True,
        "process-allowlist",
        "operation enabled within configured limits",
        digest,
    )


@dataclass(frozen=True)
class DecisionRecord:
    sequence: int
    decision: Decision
    argument_count: int
    argument_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "decision": self.decision.to_dict(),
            "redacted": {
                "arguments": "<redacted>",
                "count": self.argument_count,
                "bytes": self.argument_bytes,
            },
        }


class DecisionLedger:
    """In-memory append-only decision history scoped to one stable run ID."""

    def __init__(self, run_id: str) -> None:
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise ValueError("invalid run_id")
        self.run_id = run_id
        self._records: list[DecisionRecord] = []

    def append(self, request: Request, decision: Decision) -> DecisionRecord:
        if request.run_id != self.run_id or decision.run_id != self.run_id:
            raise ValueError("ledger run_id mismatch")
        if (
            decision.request_digest
            != hashlib.sha256(
                json.dumps(
                    request.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
                ).encode("utf-8")
            ).hexdigest()
        ):
            raise ValueError("decision does not correspond to request")
        record = DecisionRecord(
            sequence=len(self._records) + 1,
            decision=decision,
            argument_count=len(request.arguments),
            argument_bytes=sum(len(arg.encode("utf-8")) for arg in request.arguments),
        )
        self._records.append(record)
        return record

    @property
    def records(self) -> tuple[DecisionRecord, ...]:
        return tuple(self._records)
