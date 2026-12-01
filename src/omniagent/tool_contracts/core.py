"""Deterministic semantic-version contract negotiation and JSON payload checks."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

_SEMVER = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)
_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}


class ContractError(ValueError):
    """Invalid contract definition or payload size."""


@dataclass(frozen=True, order=True)
class Field:
    name: str
    type: str
    required: bool = True

    def __post_init__(self) -> None:
        if not self.name or self.type not in _TYPES:
            raise ContractError(f"invalid field {self.name!r} type {self.type!r}")


@dataclass(frozen=True)
class Contract:
    tool: str
    version: str
    fields: tuple[Field, ...]
    capabilities: frozenset[str] = frozenset()
    max_payload_bytes: int = 1_048_576

    def __post_init__(self) -> None:
        if not self.tool or not _SEMVER.fullmatch(self.version):
            raise ContractError("tool name and semantic version are required")
        if self.max_payload_bytes < 1:
            raise ContractError("max_payload_bytes must be positive")
        names = [field.name for field in self.fields]
        if len(names) != len(set(names)):
            raise ContractError("field names must be unique")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Contract:
        return cls(
            str(data["tool"]),
            str(data["version"]),
            tuple(
                Field(str(f["name"]), str(f["type"]), bool(f.get("required", True)))
                for f in data.get("fields", [])
            ),
            frozenset(data.get("capabilities", [])),
            int(data.get("max_payload_bytes", 1_048_576)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "version": self.version,
            "fields": [
                {"name": f.name, "type": f.type, "required": f.required}
                for f in sorted(self.fields, key=lambda item: item.name)
            ],
            "capabilities": sorted(self.capabilities),
            "max_payload_bytes": self.max_payload_bytes,
        }


@dataclass(frozen=True)
class Rejection:
    version: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class NegotiationReport:
    selected: Contract | None
    rejected: tuple[Rejection, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "selected": self.selected.to_dict() if self.selected else None,
            "rejected": [
                {"version": item.version, "reasons": list(item.reasons)} for item in self.rejected
            ],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class ValidationDiagnostic:
    path: str
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "code": self.code, "message": self.message}


def _version_key(version: str) -> tuple[int, int, int, int, str]:
    match = _SEMVER.fullmatch(version)
    if not match:
        raise ContractError(f"invalid semantic version: {version}")
    major, minor, patch, prerelease = match.groups()
    return int(major), int(minor), int(patch), int(prerelease is None), prerelease or ""


def negotiate(
    provider: list[Contract],
    consumer: Contract,
    *,
    required_capabilities: frozenset[str] = frozenset(),
) -> NegotiationReport:
    """Choose the highest compatible provider version; explain all rejected candidates."""
    rejections: list[Rejection] = []
    accepted: list[Contract] = []
    consumer_fields = {field.name: field for field in consumer.fields}
    for candidate in provider:
        reasons: list[str] = []
        if candidate.tool != consumer.tool:
            reasons.append("tool name differs")
        if _version_key(candidate.version)[0] != _version_key(consumer.version)[0]:
            reasons.append("major version differs")
        absent = required_capabilities - candidate.capabilities
        if absent:
            reasons.append("missing capabilities: " + ", ".join(sorted(absent)))
        candidate_fields = {field.name: field for field in candidate.fields}
        for name, expected in sorted(consumer_fields.items()):
            actual = candidate_fields.get(name)
            if expected.required and actual is None:
                reasons.append(f"missing required field: {name}")
            elif actual is not None and actual.type != expected.type:
                reasons.append(f"field type differs: {name} ({actual.type} != {expected.type})")
            elif expected.required and actual is not None and not actual.required:
                reasons.append(f"field is optional in provider: {name}")
        for name, actual in sorted(candidate_fields.items()):
            if actual.required and name not in consumer_fields:
                reasons.append(f"provider requires unsupported field: {name}")
        if reasons:
            rejections.append(Rejection(candidate.version, tuple(reasons)))
        else:
            accepted.append(candidate)
    selected = max(accepted, key=lambda c: _version_key(c.version), default=None)
    rejections.sort(key=lambda r: _version_key(r.version))
    return NegotiationReport(selected, tuple(rejections))


def validate_payload(
    contract: Contract, payload: Any, *, direction: str = "request"
) -> tuple[ValidationDiagnostic, ...]:
    """Validate a JSON object with bounded encoded size and deterministic diagnostics."""
    if direction not in {"request", "response"}:
        raise ContractError("direction must be request or response")
    try:
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    except (TypeError, ValueError) as exc:
        return (ValidationDiagnostic("$", "invalid_json", str(exc)),)
    if len(encoded) > contract.max_payload_bytes:
        return (
            ValidationDiagnostic(
                "$", "payload_too_large", f"payload exceeds {contract.max_payload_bytes} bytes"
            ),
        )
    if not isinstance(payload, dict):
        return (ValidationDiagnostic("$", "type_mismatch", "expected object"),)
    fields = {field.name: field for field in contract.fields}
    issues: list[ValidationDiagnostic] = []
    for name, field in sorted(fields.items()):
        if name not in payload:
            if field.required:
                issues.append(
                    ValidationDiagnostic(
                        f"$.{name}", "missing_required", "required field is missing"
                    )
                )
            continue
        value = payload[name]
        valid = {
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "string": lambda v: isinstance(v, str),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "boolean": lambda v: isinstance(v, bool),
            "null": lambda v: v is None,
        }[field.type](value)
        if not valid:
            issues.append(
                ValidationDiagnostic(f"$.{name}", "type_mismatch", f"expected {field.type}")
            )
    return tuple(issues)
