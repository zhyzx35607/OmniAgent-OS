"""Reusable input field definitions for saved DAG workflows."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

_FIELD_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,127}$")
_KINDS = {"json", "text", "textarea", "number", "select"}


def _json_value(value: Any, label: str) -> None:
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label} must be a JSON value") from error


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


@dataclass(frozen=True)
class WorkflowInputOption:
    """A selectable label and the value passed to its workflow task."""

    label: str
    value: str | int | float | bool

    def __post_init__(self) -> None:
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError("workflow input option label is required")
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise ValueError("workflow input option value must be finite")
        if not isinstance(self.value, (str, int, float, bool)):
            raise ValueError("workflow input option value must be text or a number")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> WorkflowInputOption:
        if not isinstance(value, Mapping):
            raise ValueError("each workflow input option must be an object")
        return cls(label=value.get("label"), value=value.get("value"))

    def to_dict(self) -> dict[str, Any]:
        return {"label": self.label, "value": self.value}


@dataclass(frozen=True)
class WorkflowInputField:
    """A named form input mapped to one task's complete input value."""

    task_id: str
    name: str
    label: str
    description: str = ""
    kind: str = "json"
    required: bool = False
    default: Any = None
    options: tuple[WorkflowInputOption, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("workflow input task_id is required")
        if not isinstance(self.name, str) or not _FIELD_NAME.fullmatch(self.name):
            raise ValueError("workflow input name must be a simple identifier")
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError("workflow input label is required")
        if not isinstance(self.description, str):
            raise ValueError("workflow input description must be text")
        if not isinstance(self.kind, str) or self.kind not in _KINDS:
            raise ValueError(f"unsupported workflow input kind {self.kind!r}")
        if not isinstance(self.required, bool):
            raise ValueError("workflow input required must be a boolean")
        if not isinstance(self.options, tuple) or not all(
            isinstance(option, WorkflowInputOption) for option in self.options
        ):
            raise ValueError("workflow input options must contain workflow input options")
        if self.kind == "select":
            if not self.options:
                raise ValueError("select workflow inputs require at least one option")
            option_values = [json.dumps(option.value, allow_nan=False) for option in self.options]
            if len(option_values) != len(set(option_values)):
                raise ValueError("workflow input option values must be unique")
        elif self.options:
            raise ValueError("only select workflow inputs can have options")
        if self.default is not None:
            self.validate_value(self.default, "default")

    def validate_value(self, value: Any, source: str = "value") -> None:
        if self.kind in {"text", "textarea"} and not isinstance(value, str):
            raise ValueError(f"workflow input {self.name!r} {source} must be text")
        if self.kind == "number" and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or (isinstance(value, float) and not math.isfinite(value))
        ):
            raise ValueError(f"workflow input {self.name!r} {source} must be a finite number")
        if self.kind == "select" and not any(
            type(value) is type(option.value) and value == option.value
            for option in self.options
        ):
            raise ValueError(f"workflow input {self.name!r} {source} is not an available option")
        _json_value(value, f"workflow input {self.name!r} {source}")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> WorkflowInputField:
        if not isinstance(value, Mapping):
            raise ValueError("each workflow input field must be an object")
        raw_options = value.get("options", [])
        if not isinstance(raw_options, list):
            raise ValueError("workflow input options must be a list")
        return cls(
            task_id=value.get("task_id"),
            name=value.get("name"),
            label=value.get("label"),
            description=value.get("description", ""),
            # Older definitions used an untyped JSON editor.
            kind=value.get("kind", "json"),
            required=value.get("required", False),
            default=value.get("default"),
            options=tuple(WorkflowInputOption.from_dict(option) for option in raw_options),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "name": self.name,
            "label": self.label,
            "description": self.description,
            "kind": self.kind,
            "required": self.required,
            "default": self.default,
            "options": [option.to_dict() for option in self.options],
        }


def validate_workflow_input_values(
    fields: tuple[WorkflowInputField, ...], values: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Validate submitted task values and apply configured defaults."""
    if values is None:
        values = {}
    if not isinstance(values, Mapping) or any(not isinstance(key, str) for key in values):
        raise ValueError("workflow values must be an object keyed by task id")
    fields_by_task = {field.task_id: field for field in fields}
    unknown = set(values) - set(fields_by_task)
    if unknown:
        task_id = sorted(unknown)[0]
        raise ValueError(f"workflow value references an unconfigured task {task_id!r}")

    validated = {}
    for field in fields:
        if field.task_id in values:
            value = values[field.task_id]
        elif field.default is not None:
            value = field.default
        elif field.required:
            raise ValueError(f"workflow input {field.name!r} is required")
        else:
            continue

        if field.required and _is_empty(value):
            raise ValueError(f"workflow input {field.name!r} is required")
        field.validate_value(value)
        validated[field.task_id] = value
    return validated


__all__ = [
    "WorkflowInputField",
    "WorkflowInputOption",
    "validate_workflow_input_values",
]
