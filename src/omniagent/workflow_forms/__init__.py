"""User-facing forms for supplying inputs to saved task workflows."""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from ..task_recipes import RecipeField, redact_credentials

_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_KINDS = {"text", "textarea", "number", "select"}


@dataclass(frozen=True)
class FormOption:
    """A visible choice and the value passed to its bound workflow variable."""

    label: str
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError("选项名称不能为空。")
        if not isinstance(self.value, str) or not self.value:
            raise ValueError("选项对应的工作流值不能为空。")
        object.__setattr__(self, "label", redact_credentials(self.label.strip()))
        object.__setattr__(self, "value", redact_credentials(self.value))

    def to_dict(self) -> dict[str, str]:
        return {"label": self.label, "value": self.value}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> FormOption:
        if set(value) - {"label", "value"}:
            raise ValueError("选项只支持名称和工作流值。")
        return cls(label=value["label"], value=value["value"])


@dataclass(frozen=True)
class FormField:
    """A form control bound to one existing task recipe input variable."""

    variable: str
    label: str
    description: str = ""
    default: str = ""
    required: bool = True
    kind: str = "text"
    options: tuple[FormOption, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.variable, str) or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_]{0,63}", self.variable
        ):
            raise ValueError("表单字段必须绑定有效的工作流输入变量。")
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError("表单字段名称不能为空。")
        if not isinstance(self.description, str):
            raise ValueError("字段说明必须是文本。")
        if not isinstance(self.default, (str, int, float)) or isinstance(
            self.default, bool
        ):
            raise ValueError("字段默认值必须是文本或数字。")
        if not isinstance(self.required, bool):
            raise ValueError("字段必填设置必须是布尔值。")
        if self.kind not in _KINDS:
            raise ValueError("字段类型必须是文本、多行文本、数字或选项。")

        default = str(self.default)
        object.__setattr__(self, "label", redact_credentials(self.label.strip()))
        object.__setattr__(self, "description", redact_credentials(self.description))
        object.__setattr__(self, "default", redact_credentials(default))

        options = tuple(
            option if isinstance(option, FormOption) else FormOption.from_dict(option)
            for option in self.options
        )
        object.__setattr__(self, "options", options)
        if self.kind == "select":
            if not options:
                raise ValueError("选项字段至少需要一个可选项。")
            option_values = [option.value for option in options]
            if len(option_values) != len(set(option_values)):
                raise ValueError("选项对应的工作流值不能重复。")
            if default and default not in option_values:
                raise ValueError("选项字段的默认值必须对应其中一个选项。")
        elif options:
            raise ValueError("只有选项字段可以配置选项。")
        if self.kind == "number" and default:
            _number_text(default, self.label)

    def to_dict(self) -> dict[str, Any]:
        return {
            "variable": self.variable,
            "label": self.label,
            "description": self.description,
            "default": self.default,
            "required": self.required,
            "kind": self.kind,
            "options": [option.to_dict() for option in self.options],
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> FormField:
        if set(value) - {
            "variable", "label", "description", "default", "required", "kind", "options"
        }:
            raise ValueError("表单字段包含不支持的属性。")
        raw_options = value.get("options", [])
        if not isinstance(raw_options, list):
            raise ValueError("选项字段的选项必须是列表。")
        options = tuple(
            option if isinstance(option, FormOption) else FormOption.from_dict(option)
            for option in raw_options
        )
        return cls(
            variable=value["variable"],
            label=value["label"],
            description=value.get("description", ""),
            default=value.get("default", ""),
            required=value.get("required", True),
            kind=value.get("kind", "text"),
            options=options,
        )


@dataclass(frozen=True)
class WorkflowForm:
    """Saved form presentation for the inputs of one existing workflow."""

    workflow_id: str
    fields: tuple[FormField, ...]
    version: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.workflow_id, str) or not _IDENTIFIER.fullmatch(
            self.workflow_id
        ):
            raise ValueError("表单必须绑定一个有效的工作流编号。")
        if self.version != 1:
            raise ValueError("不支持此表单配置版本。")
        fields = tuple(
            field if isinstance(field, FormField) else FormField.from_dict(field)
            for field in self.fields
        )
        variables = [field.variable for field in fields]
        if len(variables) != len(set(variables)):
            raise ValueError("表单不能重复绑定同一个工作流输入变量。")
        if not fields:
            raise ValueError("表单至少需要一个字段。")
        object.__setattr__(self, "fields", fields)

    @classmethod
    def create(
        cls, workflow_id: str, fields: Sequence[FormField | Mapping[str, Any]]
    ) -> WorkflowForm:
        return cls(
            workflow_id=workflow_id,
            fields=tuple(
                field if isinstance(field, FormField) else FormField.from_dict(field)
                for field in fields
            ),
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> WorkflowForm:
        if set(value) - {"version", "workflow_id", "fields"}:
            raise ValueError("表单配置包含不支持的属性。")
        if value.get("version", 1) != 1:
            raise ValueError("不支持此表单配置版本。")
        raw_fields = value.get("fields")
        if not isinstance(raw_fields, list):
            raise ValueError("表单字段必须是列表。")
        return cls(
            workflow_id=value["workflow_id"],
            fields=tuple(FormField.from_dict(field) for field in raw_fields),
            version=1,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "workflow_id": self.workflow_id,
            "fields": [field.to_dict() for field in self.fields],
        }

    def validate_bindings(self, recipe_fields: Sequence[RecipeField]) -> None:
        known = {field.name for field in recipe_fields}
        unknown = {field.variable for field in self.fields} - known
        if unknown:
            raise ValueError("表单引用了不存在的工作流输入变量：" + "、".join(sorted(unknown)))


class WorkflowFormStore:
    """Store form metadata beside a workspace's other local workflow data."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def save(
        self, form: WorkflowForm, recipe_fields: Sequence[RecipeField] | None = None
    ) -> WorkflowForm:
        if recipe_fields is not None:
            form.validate_bindings(recipe_fields)
        path = self._path(form.workflow_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        temporary.write_text(
            json.dumps(form.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
        return form

    def get(self, workflow_id: str) -> WorkflowForm:
        value = json.loads(self._path(workflow_id).read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("表单配置必须是 JSON 对象。")
        form = WorkflowForm.from_dict(value)
        if form.workflow_id != workflow_id:
            raise ValueError("表单配置中的工作流编号不匹配。")
        return form

    def delete(self, workflow_id: str) -> None:
        self._path(workflow_id).unlink(missing_ok=True)

    def _path(self, workflow_id: str) -> Path:
        if not isinstance(workflow_id, str) or not _IDENTIFIER.fullmatch(workflow_id):
            raise ValueError("无效的工作流编号。")
        return self.root / f"{workflow_id}.json"


def map_form_values(
    form: WorkflowForm,
    recipe_fields: Sequence[RecipeField],
    values: Mapping[str, Any],
) -> dict[str, str]:
    """Validate visible values and return all recipe inputs for the normal runner."""
    form.validate_bindings(recipe_fields)
    if not isinstance(values, Mapping):
        raise ValueError("表单输入必须是对象。")

    configured = {field.variable: field for field in form.fields}
    unknown = set(values) - configured.keys()
    if unknown:
        raise ValueError("表单包含未配置的输入项：" + "、".join(sorted(unknown)))

    mapped: dict[str, str] = {}
    for recipe_field in recipe_fields:
        form_field = configured.get(recipe_field.name)
        if form_field is None:
            mapped[recipe_field.name] = recipe_field.default
            continue

        raw = values.get(form_field.variable, form_field.default)
        if raw is None:
            raw = ""
        if not isinstance(raw, (str, int, float)) or isinstance(raw, bool):
            raise ValueError(f"“{form_field.label}”的输入格式无效。")
        value = str(raw)
        if form_field.required and not value.strip():
            raise ValueError(f"请填写必填项“{form_field.label}”。")
        if form_field.kind == "number" and value:
            value = _number_text(value, form_field.label)
        elif form_field.kind == "select" and value:
            option_values = {option.value for option in form_field.options}
            if value not in option_values:
                raise ValueError(f"请为“{form_field.label}”选择有效选项。")
        mapped[recipe_field.name] = value
    return mapped


def _number_text(value: str, label: str) -> str:
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError) as error:
        raise ValueError(f"“{label}”必须填写有效数字。") from error
    if not number.is_finite():
        raise ValueError(f"“{label}”必须填写有效数字。")
    return value


__all__ = [
    "FormField",
    "FormOption",
    "WorkflowForm",
    "WorkflowFormStore",
    "map_form_values",
]
