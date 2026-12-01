"""Canonical capability tokens with attenuating delegation and replayable decisions."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

_DOMAIN = b"omniagent-capability-token-v1\0"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


@dataclass(frozen=True, order=True)
class ResourceScope:
    """A resource namespace and path prefix; '*' is accepted only as a trailing wildcard."""

    resource: str
    path: str = "*"

    def __post_init__(self) -> None:
        if not _ID.fullmatch(self.resource) or not self.path or "\x00" in self.path:
            raise ValueError("invalid resource scope")
        if "*" in self.path and self.path != "*" and not self.path.endswith("/*"):
            raise ValueError("scope wildcard must be a terminal path wildcard")
        normalized = self.path.rstrip("/")
        if normalized and any(part in {".", ".."} for part in normalized.split("/")):
            raise ValueError("scope path cannot traverse directories")

    def contains(self, requested: ResourceScope) -> bool:
        if self.resource != requested.resource:
            return False
        if self.path == "*":
            return True
        if requested.path == "*":
            return self.path == "*"
        if self.path.endswith("/*"):
            prefix = self.path[:-2].rstrip("/")
            return requested.path == prefix or requested.path.startswith(prefix + "/")
        return self.path.rstrip("/") == requested.path.rstrip("/")

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "resource": self.resource}


@dataclass(frozen=True)
class Capability:
    token_id: str
    subject: str
    tools: tuple[str, ...]
    scopes: tuple[ResourceScope, ...]
    issued_at: int
    expires_at: int
    parent_id: str | None = None
    chain: tuple[str, ...] = ()
    version: int = 1

    def __post_init__(self) -> None:
        if not _ID.fullmatch(self.token_id) or not _ID.fullmatch(self.subject):
            raise ValueError("invalid capability identity")
        if self.parent_id is not None and not _ID.fullmatch(self.parent_id):
            raise ValueError("invalid parent token id")
        if self.version != 1 or self.issued_at < 0 or self.expires_at <= self.issued_at:
            raise ValueError("invalid capability version or expiry")
        if (tuple(sorted(set(self.tools))) != self.tools
                or any(not _ID.fullmatch(x) for x in self.tools)):
            raise ValueError("tools must be unique, valid, and sorted")
        if tuple(sorted(set(self.scopes))) != self.scopes:
            raise ValueError("scopes must be unique and sorted")
        if self.parent_id is None and self.chain:
            raise ValueError("root capability cannot have a delegation chain")
        if self.parent_id is not None and (not self.chain or self.chain[-1] != self.parent_id):
            raise ValueError("delegation chain must end with the parent token")
        if len(set(self.chain)) != len(self.chain) or self.token_id in self.chain:
            raise ValueError("delegation chain contains a cycle")

    def to_dict(self) -> dict[str, Any]:
        return {"chain": list(self.chain), "expires_at": self.expires_at,
                "issued_at": self.issued_at, "parent_id": self.parent_id,
                "scopes": [s.to_dict() for s in self.scopes], "subject": self.subject,
                "token_id": self.token_id, "tools": list(self.tools), "version": self.version}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Capability:
        required = {"chain", "expires_at", "issued_at", "parent_id", "scopes", "subject",
                    "token_id", "tools", "version"}
        if set(data) != required:
            raise ValueError("invalid capability fields")
        scopes = tuple(sorted(ResourceScope(**s) for s in data["scopes"]))
        return cls(data["token_id"], data["subject"], tuple(data["tools"]), scopes,
                   data["issued_at"], data["expires_at"], data["parent_id"],
                   tuple(data["chain"]), data["version"])


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    token_id: str


def evaluate(capability: Capability, *, subject: str, tool: str, resource: ResourceScope,
             now: int) -> Decision:
    if subject != capability.subject:
        return Decision(False, "subject_mismatch", capability.token_id)
    if now >= capability.expires_at:
        return Decision(False, "expired", capability.token_id)
    if tool not in capability.tools:
        return Decision(False, "tool_not_granted", capability.token_id)
    if not any(scope.contains(resource) for scope in capability.scopes):
        return Decision(False, "resource_scope_denied", capability.token_id)
    return Decision(True, "allowed", capability.token_id)


class CapabilityError(ValueError):
    """Invalid, expired, revoked, or insufficient capability."""


class CapabilityAuthority:
    """Issues HMAC-signed tokens and verifies them with explicit revocation checks."""

    def __init__(self, key: bytes, *, max_delegation_depth: int = 4,
                 clock: Any = time.time):
        if len(key) < 32:
            raise ValueError("signing key must contain at least 32 bytes")
        if max_delegation_depth < 0:
            raise ValueError("maximum delegation depth cannot be negative")
        self._key = bytes(key)
        self.max_delegation_depth = max_delegation_depth
        self._clock = clock
        self._revoked: set[str] = set()

    def _sign(self, payload: str) -> str:
        return hmac.new(self._key, _DOMAIN + payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def issue(self, *, token_id: str, subject: str, tools: Iterable[str],
              scopes: Iterable[ResourceScope], ttl_seconds: int,
              now: int | None = None) -> str:
        issued = int(self._clock()) if now is None else now
        capability = Capability(token_id, subject, tuple(sorted(set(tools))),
                                tuple(sorted(set(scopes))), issued, issued + ttl_seconds)
        return self._pack(capability)

    def delegate(self, parent_token: str, *, token_id: str, subject: str,
                 tools: Iterable[str], scopes: Iterable[ResourceScope], ttl_seconds: int,
                 now: int | None = None) -> str:
        current = int(self._clock()) if now is None else now
        parent = self.verify(parent_token, now=current)
        if len(parent.chain) + 1 > self.max_delegation_depth:
            raise CapabilityError("delegation_depth_exceeded")
        child_tools, child_scopes = tuple(sorted(set(tools))), tuple(sorted(set(scopes)))
        if not set(child_tools).issubset(parent.tools):
            raise CapabilityError("delegation_tool_escalation")
        if not all(any(parent_scope.contains(child_scope) for parent_scope in parent.scopes)
                   for child_scope in child_scopes):
            raise CapabilityError("delegation_scope_escalation")
        expires = min(current + ttl_seconds, parent.expires_at)
        if expires <= current:
            raise CapabilityError("delegation_expired")
        capability = Capability(token_id, subject, child_tools, child_scopes, current, expires,
                                parent.token_id, (*parent.chain, parent.token_id))
        return self._pack(capability)

    def _pack(self, capability: Capability) -> str:
        payload = canonical_json(capability.to_dict())
        return canonical_json({"payload": capability.to_dict(), "signature": self._sign(payload)})

    def verify(self, token: str, *, now: int | None = None) -> Capability:
        try:
            if not isinstance(token, str):
                raise ValueError
            envelope = json.loads(token)
            if not isinstance(envelope, dict):
                raise ValueError
            if set(envelope) != {"payload", "signature"}:
                raise ValueError
            capability = Capability.from_dict(envelope["payload"])
            signature = envelope["signature"]
            if not isinstance(signature, str) or not hmac.compare_digest(
                    signature, self._sign(canonical_json(capability.to_dict()))):
                raise CapabilityError("invalid_signature")
        except CapabilityError:
            raise
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            raise CapabilityError("malformed_token") from exc
        if capability.token_id in self._revoked:
            raise CapabilityError("revoked")
        if len(capability.chain) > self.max_delegation_depth:
            raise CapabilityError("delegation_depth_exceeded")
        if (now if now is not None else int(self._clock())) >= capability.expires_at:
            raise CapabilityError("expired")
        return capability

    def revoke(self, token_id: str) -> None:
        if not _ID.fullmatch(token_id):
            raise ValueError("invalid token id")
        self._revoked.add(token_id)

    def authorize(self, token: str, *, subject: str, tool: str, resource: ResourceScope,
                  now: int | None = None) -> Decision:
        token_id = _token_id_hint(token)
        try:
            capability = self.verify(token, now=now)
            decision = evaluate(capability, subject=subject, tool=tool, resource=resource,
                                now=int(self._clock()) if now is None else now)
            return decision
        except CapabilityError as exc:
            return Decision(False, str(exc), token_id)


@dataclass(frozen=True)
class AuditRecord:
    sequence: int
    subject: str
    tool: str
    resource: ResourceScope
    allowed: bool
    reason: str
    token_id: str

    def to_dict(self) -> dict[str, Any]:
        return {"allowed": self.allowed, "reason": self.reason, "resource": self.resource.to_dict(),
                "sequence": self.sequence, "subject": self.subject, "token_id": self.token_id,
                "tool": self.tool}


class CapabilityVerifier(CapabilityAuthority):
    """Runtime gate that rejects unauthorized tool calls and emits secret-free audit JSONL."""

    def __init__(self, key: bytes, *, max_delegation_depth: int = 4,
                 clock: Any = time.time):
        super().__init__(key, max_delegation_depth=max_delegation_depth, clock=clock)
        self._audit: list[AuditRecord] = []

    @property
    def audit_records(self) -> tuple[AuditRecord, ...]:
        return tuple(self._audit)

    def invoke(self, token: str, *, subject: str, tool: str, resource: ResourceScope,
               handler: Any, now: int | None = None) -> Any:
        decision = self.authorize(token, subject=subject, tool=tool, resource=resource, now=now)
        self._audit.append(AuditRecord(len(self._audit), subject, tool, resource,
                                       decision.allowed, decision.reason, decision.token_id))
        if not decision.allowed:
            raise CapabilityError(decision.reason)
        return handler()

    def audit_jsonl(self) -> str:
        return "".join(canonical_json(record.to_dict()) + "\n" for record in self._audit)


def _token_id_hint(token: str) -> str:
    try:
        payload = json.loads(token).get("payload", {})
        value = payload.get("token_id", "unknown") if isinstance(payload, dict) else "unknown"
        return value if isinstance(value, str) and _ID.fullmatch(value) else "unknown"
    except (ValueError, TypeError, AttributeError):
        return "unknown"
