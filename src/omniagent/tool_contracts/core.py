"""Versioned tool schemas, deterministic runtime validation, and compatibility checks."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any

_SEMVER = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)
_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}
_DEFAULT_MAX_DIAGNOSTICS = 100


class ContractError(ValueError):
    """Invalid contract definition or validation options."""


@dataclass(frozen=True, order=True)
class Field:
    name: str
    type: str
    required: bool = True
    enum: tuple[Any, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None
    properties: tuple[Field, ...] = ()
    items: Field | None = None

    def __post_init__(self) -> None:
        if not self.name or self.type not in _TYPES:
            raise ContractError(f"invalid field {self.name!r} type {self.type!r}")
        if self.enum is not None:
            if not self.enum or len({json.dumps(v, sort_keys=True) for v in self.enum}) != len(
                self.enum
            ):
                raise ContractError(f"enum for {self.name!r} must be non-empty and unique")
            try:
                for value in self.enum:
                    json.dumps(value, sort_keys=True, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise ContractError(f"enum for {self.name!r} must contain JSON values") from exc
            if any(not _type_matches(value, self.type) for value in self.enum):
                raise ContractError(f"enum values for {self.name!r} must match its type")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ContractError(f"minimum exceeds maximum for {self.name!r}")
        for bound in (self.minimum, self.maximum):
            if bound is not None and (
                not isinstance(bound, (int, float)) or not math.isfinite(bound)
            ):
                raise ContractError(f"bounds for {self.name!r} must be finite numbers")
        names = [field.name for field in self.properties]
        if len(names) != len(set(names)):
            raise ContractError(f"nested field names must be unique in {self.name!r}")
        if self.type != "object" and self.properties:
            raise ContractError("properties are only valid for object fields")
        if self.type != "array" and self.items is not None:
            raise ContractError("items is only valid for array fields")
        if (self.minimum is not None or self.maximum is not None) and self.type not in {
            "integer",
            "number",
            "string",
            "array",
            "object",
        }:
            raise ContractError("bounds require a numeric, string, array, or object field")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Field:
        return cls(
            name=str(data["name"]),
            type=str(data["type"]),
            required=bool(data.get("required", True)),
            enum=tuple(data["enum"]) if "enum" in data else None,
            minimum=data.get("minimum", data.get("min_length", data.get("min_items"))),
            maximum=data.get("maximum", data.get("max_length", data.get("max_items"))),
            properties=tuple(cls.from_dict(item) for item in data.get("properties", ())),
            items=cls.from_dict({"name": "[]", **data["items"]}) if data.get("items") else None,
        )

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"name": self.name, "type": self.type, "required": self.required}
        if self.enum is not None:
            result["enum"] = list(self.enum)
        if self.minimum is not None:
            result["minimum"] = self.minimum
        if self.maximum is not None:
            result["maximum"] = self.maximum
        if self.properties:
            result["properties"] = [item.to_dict() for item in sorted(self.properties)]
        if self.items is not None:
            item = self.items.to_dict()
            item.pop("name")
            result["items"] = item
        return result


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
            tuple(Field.from_dict(field) for field in data.get("fields", [])),
            frozenset(data.get("capabilities", [])),
            int(data.get("max_payload_bytes", 1_048_576)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "version": self.version,
            "fields": [field.to_dict() for field in sorted(self.fields)],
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
                {"version": row.version, "reasons": list(row.reasons)} for row in self.rejected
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


@dataclass(frozen=True)
class CompatibilityChange:
    path: str
    classification: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "classification": self.classification, "reason": self.reason}


@dataclass(frozen=True)
class CompatibilityReport:
    classification: str
    changes: tuple[CompatibilityChange, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "classification": self.classification,
            "changes": [change.to_dict() for change in self.changes],
        }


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
    """Choose the highest compatible provider version and explain rejected candidates."""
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
        (rejections if reasons else accepted).append(
            Rejection(candidate.version, tuple(reasons)) if reasons else candidate
        )
    selected = max(accepted, key=lambda contract: _version_key(contract.version), default=None)
    rejections.sort(key=lambda item: _version_key(item.version))
    return NegotiationReport(selected, tuple(rejections))


def _type_matches(value: Any, expected: str) -> bool:
    checks = {
        "object": lambda item: isinstance(item, dict),
        "array": lambda item: isinstance(item, list),
        "string": lambda item: isinstance(item, str),
        "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
        "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
        "boolean": lambda item: isinstance(item, bool),
        "null": lambda item: item is None,
    }
    return checks[expected](value)


def validate_payload(
    contract: Contract,
    payload: Any,
    *,
    direction: str = "request",
    max_diagnostics: int = _DEFAULT_MAX_DIAGNOSTICS,
) -> tuple[ValidationDiagnostic, ...]:
    """Validate request inputs or response outputs with bounded path-specific diagnostics."""
    if direction not in {"request", "response", "input", "output"}:
        raise ContractError("direction must be request/input or response/output")
    if max_diagnostics < 1:
        raise ContractError("max_diagnostics must be positive")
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
    issues: list[ValidationDiagnostic] = []

    def add(path: str, code: str, message: str) -> None:
        if len(issues) < max_diagnostics:
            issues.append(ValidationDiagnostic(path, code, message))

    def validate_field(field: Field, value: Any, path: str) -> None:
        if not _type_matches(value, field.type):
            add(path, "type_mismatch", f"expected {field.type}")
            return
        if field.enum is not None and value not in field.enum:
            add(path, "enum_mismatch", "value is not an allowed enum member")
        if field.minimum is not None or field.maximum is not None:
            if field.type in {"integer", "number"}:
                measured = value
            elif field.type == "string":
                measured = len(value)
            elif field.type == "array":
                measured = len(value)
            else:
                measured = len(value)
            if field.minimum is not None and measured < field.minimum:
                add(path, "below_minimum", f"value is below minimum {field.minimum}")
            if field.maximum is not None and measured > field.maximum:
                add(path, "above_maximum", f"value exceeds maximum {field.maximum}")
        if field.type == "object":
            validate_object(field.properties, value, path)
        if field.type == "array" and field.items is not None:
            for index, item_value in enumerate(value):
                validate_field(field.items, item_value, f"{path}[{index}]")

    def validate_object(fields: tuple[Field, ...], value: dict[str, Any], path: str) -> None:
        for field in sorted(fields):
            field_path = f"{path}.{field.name}"
            if field.name not in value:
                if field.required:
                    add(field_path, "missing_required", "required field is missing")
                continue
            validate_field(field, value[field.name], field_path)

    validate_object(contract.fields, payload, "$")
    return tuple(issues)


def compare_contracts(old: Contract, new: Contract) -> CompatibilityReport:
    """Classify changes from an old contract to a new contract for existing callers."""
    changes: list[CompatibilityChange] = []

    def add(path: str, breaking: bool, reason: str) -> None:
        changes.append(CompatibilityChange(path, "breaking" if breaking else "compatible", reason))

    if old.tool != new.tool:
        add("$.tool", True, "tool identity changed")
    old_fields = {field.name: field for field in old.fields}
    new_fields = {field.name: field for field in new.fields}

    def compare_fields(before: dict[str, Field], after: dict[str, Field], prefix: str) -> None:
        for name in sorted(before.keys() - after.keys()):
            add(f"{prefix}.{name}", True, "field was removed")
        for name in sorted(after.keys() - before.keys()):
            field = after[name]
            add(
                f"{prefix}.{name}",
                field.required,
                "required field was added" if field.required else "optional field was added",
            )
        for name in sorted(before.keys() & after.keys()):
            left, right = before[name], after[name]
            path = f"{prefix}.{name}"
            if left.type != right.type:
                add(path, True, "field type changed")
                continue
            if not left.required and right.required:
                add(path, True, "optional field became required")
            elif left.required and not right.required:
                add(path, False, "required field became optional")
            if left.enum != right.enum:
                narrowed = (
                    left.enum is not None
                    and right.enum is not None
                    and set(right.enum) < set(left.enum)
                )
                add(
                    path,
                    narrowed or (left.enum is None and right.enum is not None),
                    "enum was narrowed"
                    if narrowed or (left.enum is None and right.enum is not None)
                    else "enum was widened or removed",
                )
            if left.minimum != right.minimum or left.maximum != right.maximum:
                tightened = (
                    right.minimum is not None
                    and (left.minimum is None or right.minimum > left.minimum)
                ) or (
                    right.maximum is not None
                    and (left.maximum is None or right.maximum < left.maximum)
                )
                add(
                    path,
                    tightened,
                    "field bounds were tightened" if tightened else "field bounds were widened",
                )
            if left.properties or right.properties:
                compare_fields(
                    {field.name: field for field in left.properties},
                    {field.name: field for field in right.properties},
                    path,
                )
            if left.items and right.items:
                first_item_change = len(changes)
                compare_fields({"[]": left.items}, {"[]": right.items}, path)
                for index in range(first_item_change, len(changes)):
                    change = changes[index]
                    changes[index] = CompatibilityChange(
                        change.path.replace(".[]", "[]"),
                        change.classification,
                        change.reason,
                    )
            elif left.items != right.items:
                add(
                    path + "[]",
                    right.items is not None,
                    "array item schema was added"
                    if right.items
                    else "array item schema was removed",
                )

    compare_fields(old_fields, new_fields, "$")
    old_capabilities = old.capabilities
    for capability in sorted(old_capabilities - new.capabilities):
        add("$.capabilities." + capability, True, "capability was removed")
    for capability in sorted(new.capabilities - old_capabilities):
        add("$.capabilities." + capability, False, "capability was added")
    if new.max_payload_bytes < old.max_payload_bytes:
        add("$.max_payload_bytes", True, "payload limit was reduced")
    elif new.max_payload_bytes > old.max_payload_bytes:
        add("$.max_payload_bytes", False, "payload limit was increased")
    changes.sort(key=lambda change: (change.path, change.classification, change.reason))
    classification = (
        "breaking"
        if any(change.classification == "breaking" for change in changes)
        else "compatible"
    )
    return CompatibilityReport(classification, tuple(changes))
