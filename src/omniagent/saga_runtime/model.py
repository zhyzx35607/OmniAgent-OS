"""Versioned saga definitions and deterministic transition records."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

VERSION = 1
MAX_STEPS = 256
MAX_JSON_BYTES = 65_536
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def canonical(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False)
    if len(encoded.encode("utf-8")) > MAX_JSON_BYTES:
        raise ValueError("JSON value exceeds saga size limit")
    return encoded


def bounded_json(value: Any) -> None:
    """Validate JSON-compatible data, with limits on depth and container size."""
    canonical(value)

    def visit(item: Any, depth: int) -> None:
        if depth > 32:
            raise ValueError("JSON value exceeds saga nesting limit")
        if isinstance(item, dict):
            if len(item) > 1024 or any(not isinstance(key, str) for key in item):
                raise ValueError("invalid or oversized JSON object")
            for child in item.values():
                visit(child, depth + 1)
        elif isinstance(item, list):
            if len(item) > 4096:
                raise ValueError("oversized JSON array")
            for child in item:
                visit(child, depth + 1)
        elif item is not None and not isinstance(item, str | int | float | bool):
            raise ValueError("value is not JSON-compatible")

    visit(value, 0)


def identifier(value: Any, field: str) -> None:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"invalid {field}")


@dataclass(frozen=True)
class IdempotencyKey:
    value: str
    version: int = VERSION

    def __post_init__(self) -> None:
        if self.version != VERSION:
            raise ValueError("unsupported idempotency-key version")
        identifier(self.value, "idempotency key")


@dataclass(frozen=True)
class Compensation:
    tool: str
    input: Any
    version: int = VERSION

    def __post_init__(self) -> None:
        if self.version != VERSION:
            raise ValueError("unsupported compensation version")
        identifier(self.tool, "compensation tool")
        bounded_json(self.input)


@dataclass(frozen=True)
class SagaStep:
    step_id: str
    tool: str
    input: Any
    idempotency_key: IdempotencyKey
    compensation: Compensation
    version: int = VERSION

    def __post_init__(self) -> None:
        if self.version != VERSION:
            raise ValueError("unsupported step version")
        identifier(self.step_id, "step id")
        identifier(self.tool, "tool")
        if not isinstance(self.idempotency_key, IdempotencyKey):
            raise ValueError("step requires an idempotency key record")
        if not isinstance(self.compensation, Compensation):
            raise ValueError("step requires a compensation record")
        bounded_json(self.input)


@dataclass(frozen=True)
class Saga:
    saga_id: str
    steps: tuple[SagaStep, ...]
    version: int = VERSION

    def __post_init__(self) -> None:
        if self.version != VERSION:
            raise ValueError("unsupported saga version")
        identifier(self.saga_id, "saga id")
        if not isinstance(self.steps, tuple) or not 1 <= len(self.steps) <= MAX_STEPS:
            raise ValueError(f"saga must contain 1..{MAX_STEPS} steps")
        ids = [step.step_id for step in self.steps]
        keys = [step.idempotency_key.value for step in self.steps]
        if len(ids) != len(set(ids)) or len(keys) != len(set(keys)):
            raise ValueError("step ids and idempotency keys must be unique")

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "saga_id": self.saga_id, "steps": [
            {"version": s.version, "step_id": s.step_id, "tool": s.tool, "input": s.input,
             "idempotency_key": {"version": s.idempotency_key.version,
                                 "value": s.idempotency_key.value},
             "compensation": {"version": s.compensation.version,
                              "tool": s.compensation.tool, "input": s.compensation.input}}
            for s in self.steps]}

    @classmethod
    def from_dict(cls, value: Any) -> Saga:
        if not isinstance(value, dict) or set(value) != {"version", "saga_id", "steps"}:
            raise ValueError("invalid saga fields")
        if (type(value["version"]) is not int or value["version"] != VERSION
                or not isinstance(value["steps"], list)):
            raise ValueError("invalid saga version or steps")
        steps = []
        for raw in value["steps"]:
            if not isinstance(raw, dict) or set(raw) != {"version", "step_id", "tool", "input",
                    "idempotency_key", "compensation"}:
                raise ValueError("invalid step fields")
            key, comp = raw["idempotency_key"], raw["compensation"]
            if not isinstance(key, dict) or set(key) != {"version", "value"}:
                raise ValueError("invalid idempotency-key fields")
            if not isinstance(comp, dict) or set(comp) != {"version", "tool", "input"}:
                raise ValueError("invalid compensation fields")
            steps.append(SagaStep(raw["step_id"], raw["tool"], raw["input"],
                                  IdempotencyKey(**key), Compensation(**comp), raw["version"]))
        return cls(value["saga_id"], tuple(steps), value["version"])
