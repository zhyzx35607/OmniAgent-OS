"""Versioned, exact-match capability policy model and deterministic evaluator."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

Effect = Literal["allow", "deny"]
MAX_POLICY_BYTES = 1_048_576
MAX_GRANTS = 10_000


class PolicyError(ValueError):
    """A policy document is malformed or outside configured bounds."""


def _text(value: Any, name: str) -> None:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise PolicyError(f"{name} must be a nonempty trimmed string")
    if "*" in value:
        raise PolicyError(f"{name} cannot contain wildcards")


@dataclass(frozen=True)
class Capability:
    kind: Literal["tool", "filesystem", "network"]
    resource: str
    operation: str

    def __post_init__(self) -> None:
        if self.kind not in ("tool", "filesystem", "network"):
            raise PolicyError("capability kind must be tool, filesystem, or network")
        _text(self.resource, "resource")
        _text(self.operation, "operation")


@dataclass(frozen=True)
class Grant:
    id: str
    effect: Effect
    subject: str
    capability: Capability
    expires_at: float
    priority: int = 0

    def __post_init__(self) -> None:
        _text(self.id, "grant id")
        _text(self.subject, "subject")
        if self.effect not in ("allow", "deny"):
            raise PolicyError("effect must be allow or deny")
        if (isinstance(self.expires_at, bool) or not isinstance(self.expires_at, (int, float))
                or not math.isfinite(self.expires_at)):
            raise PolicyError("expires_at must be a finite timestamp")
        if isinstance(self.priority, bool) or not isinstance(self.priority, int):
            raise PolicyError("priority must be an integer")


@dataclass(frozen=True)
class Policy:
    grants: tuple[Grant, ...]

    def __post_init__(self) -> None:
        if len(self.grants) > MAX_GRANTS:
            raise PolicyError("policy exceeds grant limit")
        ids = [grant.id for grant in self.grants]
        if len(ids) != len(set(ids)):
            raise PolicyError("grant ids must be unique")

    @classmethod
    def from_dict(cls, data: Any) -> Policy:
        if not isinstance(data, dict) or set(data) != {"version", "grants"}:
            raise PolicyError("policy must contain version and grants only")
        if data["version"] != 1 or isinstance(data["version"], bool):
            raise PolicyError("unsupported policy version")
        rows = data["grants"]
        if not isinstance(rows, list) or len(rows) > MAX_GRANTS:
            raise PolicyError("grants must be an array within the configured limit")
        grants = []
        for row in rows:
            if not isinstance(row, dict) or set(row) - {
                "id", "effect", "subject", "capability", "expires_at", "priority"
            } or not {"id", "effect", "subject", "capability", "expires_at"} <= set(row):
                raise PolicyError("invalid grant fields")
            capability = row["capability"]
            if not isinstance(capability, dict) or set(capability) != {
                "kind", "resource", "operation"
            }:
                raise PolicyError("invalid capability fields")
            grants.append(Grant(row["id"], row["effect"], row["subject"],
                                Capability(capability["kind"], capability["resource"],
                                           capability["operation"]), row["expires_at"],
                                row.get("priority", 0)))
        return cls(tuple(grants))

    @classmethod
    def load(cls, path: str | Path) -> Policy:
        try:
            with Path(path).open("rb") as stream:
                raw = stream.read(MAX_POLICY_BYTES + 1)
            if len(raw) > MAX_POLICY_BYTES:
                raise PolicyError("policy exceeds byte limit")
            return cls.from_dict(json.loads(raw))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PolicyError(f"cannot read policy: {exc}") from exc


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    matched_grants: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate(policy: Policy, subject: str, capability: Capability, now: float) -> Decision:
    """Resolve highest-priority live exact matches, with deny winning ties."""
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
        raise ValueError("now must be a finite timestamp")
    matches = [grant for grant in policy.grants
               if grant.subject == subject and grant.capability == capability]
    live = [grant for grant in matches if now < grant.expires_at]
    if not live:
        return Decision(False, "grant_expired" if matches else "no_matching_grant", ())
    highest = max(grant.priority for grant in live)
    selected = sorted((grant for grant in live if grant.priority == highest), key=lambda x: x.id)
    denied = [grant for grant in selected if grant.effect == "deny"]
    chosen = denied or selected
    return Decision(not denied, "explicit_deny" if denied else "allowed",
                    tuple(grant.id for grant in chosen))
