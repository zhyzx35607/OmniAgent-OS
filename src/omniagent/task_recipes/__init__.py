"""Reusable task instructions with explicitly named runtime inputs."""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..submission import submit_request

DEFINITION_VERSION = 1
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_FIELD_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_PLACEHOLDER = re.compile(r"\{\{([A-Za-z][A-Za-z0-9_]*)\}\}")
_SECRET_ASSIGNMENT = re.compile(
    r"(\b(?:api[_-]?key|access[_-]?token|auth(?:orization)?|credential|password|"
    r"private[_-]?key|refresh[_-]?token|secret|token)\s*[:=]\s*)"
    r"(?:Bearer\s+[^\s,;]+|\"[^\"]*\"|'[^']*'|[^\s,;]+)",
    re.I,
)
_BEARER_SECRET = re.compile(r"\bBearer\s+[^\s,;]+", re.I)
_API_KEY_VALUE = re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{16,}\b", re.I)
_URL_SECRET_PARAMETER = re.compile(
    r"([?&](?:api[_-]?key|access[_-]?token|auth(?:orization)?|password|private[_-]?key|"
    r"refresh[_-]?token|secret|token)=)[^&#\s]+",
    re.I,
)
_URL_CREDENTIALS = re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@", re.I)


@dataclass(frozen=True)
class RecipeField:
    """One named text value supplied each time a recipe runs."""

    name: str
    label: str
    default: str = ""
    required: bool = True
    kind: str = "text"

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _FIELD_NAME.fullmatch(self.name):
            raise ValueError(f"invalid recipe field name: {self.name!r}")
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError("recipe field label is required")
        if not isinstance(self.default, str):
            raise ValueError("recipe field defaults must be text")
        object.__setattr__(self, "label", redact_credentials(self.label))
        object.__setattr__(self, "default", redact_credentials(self.default))
        if not isinstance(self.required, bool):
            raise ValueError("recipe field required must be boolean")
        if not isinstance(self.kind, str) or self.kind not in {"text", "attachment"}:
            raise ValueError("recipe field kind must be 'text' or 'attachment'")
        if self.kind == "attachment":
            object.__setattr__(self, "default", "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "default": redact_credentials(self.default),
            "required": self.required,
            "kind": self.kind,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> RecipeField:
        if set(value) - {"name", "label", "default", "required", "kind"}:
            raise ValueError("unknown recipe field properties")
        return cls(
            name=value["name"],
            label=value["label"],
            default=redact_credentials(value.get("default", "")),
            required=value.get("required", True),
            kind=value.get("kind", "text"),
        )


@dataclass(frozen=True)
class TaskRecipe:
    """Portable instructions and field definitions for launching fresh tasks."""

    id: str
    name: str
    description: str
    instruction_template: str
    fields: tuple[RecipeField, ...]
    version: int = DEFINITION_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _IDENTIFIER.fullmatch(self.id):
            raise ValueError("recipe id must be a simple non-empty identifier")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("recipe name is required")
        if not isinstance(self.description, str):
            raise ValueError("recipe description must be text")
        object.__setattr__(self, "name", redact_credentials(self.name))
        object.__setattr__(self, "description", redact_credentials(self.description))
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("recipe name is required")
        if self.version != DEFINITION_VERSION:
            raise ValueError("unsupported task recipe version")
        if not isinstance(self.instruction_template, str) or not self.instruction_template.strip():
            raise ValueError("recipe instructions are required")
        object.__setattr__(
            self, "instruction_template", redact_credentials(self.instruction_template)
        )
        names = [field.name for field in self.fields]
        if len(names) != len(set(names)):
            raise ValueError("recipe field names must be unique")
        used = set(_PLACEHOLDER.findall(self.instruction_template))
        if used != set(names):
            missing = set(names) - used
            unknown = used - set(names)
            details = []
            if missing:
                details.append(f"unused fields: {', '.join(sorted(missing))}")
            if unknown:
                details.append(f"undefined fields: {', '.join(sorted(unknown))}")
            raise ValueError("invalid recipe instruction template (" + "; ".join(details) + ")")

    @classmethod
    def create(
        cls,
        *,
        name: str,
        instruction_template: str,
        fields: Sequence[RecipeField | Mapping[str, Any]],
        description: str = "",
    ) -> TaskRecipe:
        definitions = tuple(
            field if isinstance(field, RecipeField) else RecipeField.from_dict(field)
            for field in fields
        )
        return cls(
            id=uuid.uuid4().hex,
            name=name,
            description=description,
            instruction_template=instruction_template,
            fields=definitions,
        )

    @classmethod
    def from_task(
        cls,
        *,
        name: str,
        instructions: str,
        fields: Sequence[Mapping[str, Any]],
        description: str = "",
    ) -> TaskRecipe:
        """Make fields only from explicitly selected substrings of task instructions."""
        definitions = []
        has_offsets = any("start" in row or "end" in row for row in fields)
        if has_offsets:
            encoded = instructions.encode("utf-16-le")
            selections = []
            for row in fields:
                field_name = row["name"]
                source = row.get("source")
                start = row.get("start")
                end = row.get("end")
                if (
                    not isinstance(source, str)
                    or not source
                    or type(start) is not int
                    or type(end) is not int
                    or start < 0
                    or end <= start
                    or end * 2 > len(encoded)
                ):
                    raise ValueError(f"field {field_name!r} needs a valid selected range")
                try:
                    prefix = encoded[: start * 2].decode("utf-16-le")
                    selected = encoded[start * 2 : end * 2].decode("utf-16-le")
                except UnicodeDecodeError as error:
                    raise ValueError("selected range splits a Unicode character") from error
                if selected != source:
                    raise ValueError(f"selected source text for field {field_name!r} changed")
                start_index = len(prefix)
                selections.append((start_index, start_index + len(selected), field_name))
                definitions.append(
                    RecipeField(
                        name=field_name,
                        label=row.get("label", field_name.replace("_", " ").title()),
                        default=redact_credentials(row.get("default", "")),
                        required=row.get("required", True),
                        kind=row.get("kind", "text"),
                    )
                )
            selections.sort()
            if any(
                current[0] < previous[1]
                for previous, current in zip(selections, selections[1:], strict=False)
            ):
                raise ValueError("selected variable ranges must not overlap")
            template = instructions
            for start_index, end_index, field_name in reversed(selections):
                template = (
                    template[:start_index]
                    + "{{" + field_name + "}}"
                    + template[end_index:]
                )
        else:
            template = instructions
            for row in fields:
                field_name = row["name"]
                source = row.get("source")
                if not isinstance(source, str) or not source:
                    raise ValueError(f"field {field_name!r} needs selected source text")
                if source not in template:
                    raise ValueError(
                        f"selected source text for field {field_name!r} was not found"
                    )
                template = template.replace(source, "{{" + field_name + "}}", 1)
                definitions.append(
                    RecipeField(
                        name=field_name,
                        label=row.get("label", field_name.replace("_", " ").title()),
                        default=redact_credentials(row.get("default", "")),
                        required=row.get("required", True),
                        kind=row.get("kind", "text"),
                    )
                )
        return cls.create(
            name=name,
            description=description,
            instruction_template=template,
            fields=definitions,
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> TaskRecipe:
        allowed = {
            "version",
            "id",
            "name",
            "description",
            "instruction_template",
            "fields",
        }
        if set(value) - allowed:
            raise ValueError("unknown task recipe definition properties")
        if value.get("version") != DEFINITION_VERSION:
            raise ValueError("unsupported task recipe version")
        return cls(
            id=value["id"],
            name=value["name"],
            description=value.get("description", ""),
            instruction_template=value["instruction_template"],
            fields=tuple(RecipeField.from_dict(item) for item in value["fields"]),
            version=value["version"],
        )

    def to_dict(self) -> dict[str, Any]:
        """Return only safe, portable recipe instructions and field definitions."""
        return {
            "version": self.version,
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "instruction_template": redact_credentials(self.instruction_template),
            "fields": [field.to_dict() for field in self.fields],
        }

    def render(self, values: Mapping[str, str] | None = None) -> str:
        return render_instructions(self, values or {})


def redact_credentials(value: str) -> str:
    """Remove common credential forms before reusable text is persisted."""
    if not isinstance(value, str):
        raise ValueError("recipe text values must be strings")
    value = _SECRET_ASSIGNMENT.sub(r"\1[redacted]", value)
    value = _BEARER_SECRET.sub("Bearer [redacted]", value)
    value = _API_KEY_VALUE.sub("[redacted]", value)
    value = _URL_SECRET_PARAMETER.sub(r"\1[redacted]", value)
    return _URL_CREDENTIALS.sub(r"\1[redacted]@", value)


def render_instructions(recipe: TaskRecipe, values: Mapping[str, str]) -> str:
    """Substitute only declared values and validate required fields."""
    known = {field.name for field in recipe.fields}
    unknown = set(values) - known
    if unknown:
        raise ValueError(f"unknown recipe fields: {', '.join(sorted(unknown))}")
    rendered: dict[str, str] = {}
    for field in recipe.fields:
        value = values.get(field.name, field.default)
        if not isinstance(value, str):
            raise ValueError(f"recipe field {field.name!r} must be text")
        if field.required and not value.strip():
            raise ValueError(f"recipe field {field.name!r} is required")
        rendered[field.name] = value
    return _PLACEHOLDER.sub(lambda match: rendered[match.group(1)], recipe.instruction_template)


class TaskRecipeStore:
    """JSON-backed recipe definitions and minimal run-status history."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.recipes_dir = self.root / "recipes"
        self.history_dir = self.root / "history"
        self.recipes_dir.mkdir(parents=True, exist_ok=True)
        self.history_dir.mkdir(parents=True, exist_ok=True)

    def save(self, recipe: TaskRecipe) -> TaskRecipe:
        _write_json(self._definition_path(recipe.id), recipe.to_dict())
        return recipe

    def get(self, recipe_id: str) -> TaskRecipe:
        return TaskRecipe.from_dict(_read_json(self._definition_path(recipe_id)))

    def list(self) -> list[TaskRecipe]:
        return [self.get(path.stem) for path in sorted(self.recipes_dir.glob("*.json"))]

    def import_definition(self, path: str | Path) -> TaskRecipe:
        recipe = TaskRecipe.from_dict(_read_json(Path(path)))
        if self._definition_path(recipe.id).exists():
            recipe = TaskRecipe.create(
                name=recipe.name,
                description=recipe.description,
                instruction_template=recipe.instruction_template,
                fields=recipe.fields,
            )
        return self.save(recipe)

    def record_run(self, recipe_id: str, record: Mapping[str, Any]) -> None:
        """Append run status and, when supplied, the exact submitted recipe inputs."""
        self.get(recipe_id)
        run_id = record.get("run_id")
        status = record.get("status")
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("recipe run history needs a run id")
        if not isinstance(status, str) or not status:
            raise ValueError("recipe run history needs a status")
        summary = {
            "run_id": run_id,
            "status": status,
            "created_at": datetime.now(UTC).isoformat(),
        }
        if "inputs" in record:
            inputs = record["inputs"]
            if not isinstance(inputs, Mapping) or any(
                not isinstance(name, str) for name in inputs
            ):
                raise ValueError("recipe run inputs must be a string-keyed mapping")
            summary["inputs"] = dict(inputs)
        source_run_id = record.get("source_run_id")
        if source_run_id is not None:
            if not isinstance(source_run_id, str) or not source_run_id:
                raise ValueError("recipe run source id must be non-empty text")
            summary["source_run_id"] = source_run_id
        path = self._history_path(recipe_id)
        with path.open("a", encoding="utf-8") as output:
            output.write(json.dumps(summary, sort_keys=True, separators=(",", ":")) + "\n")

    def run_history(self, recipe_id: str) -> list[dict[str, Any]]:
        self.get(recipe_id)
        path = self._history_path(recipe_id)
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    def _definition_path(self, recipe_id: str) -> Path:
        if not isinstance(recipe_id, str) or not _IDENTIFIER.fullmatch(recipe_id):
            raise ValueError("invalid recipe id")
        return self.recipes_dir / (recipe_id + ".json")

    def _history_path(self, recipe_id: str) -> Path:
        self._definition_path(recipe_id)
        return self.history_dir / (recipe_id + ".jsonl")


def submit_recipe(
    recipe: TaskRecipe,
    values: Mapping[str, str],
    *,
    trace_path: str | Path,
    scheduler_path: str | Path,
    artifacts_path: str | Path,
    policy_path: str | Path | None = None,
    approved: bool = False,
    offline: bool = False,
    provider: str | None = None,
    run_id: str | None = None,
    schedule_id: str | None = None,
    schedule_values: dict[str, str] | None = None,
    schedule_trigger: str | None = None,
    schedule_planned_at: str | None = None,
) -> dict[str, Any]:
    """Render user inputs and submit a fresh task through the shared execution path."""
    return submit_request(
        recipe.render(values),
        trace_path=trace_path,
        scheduler_path=scheduler_path,
        artifacts_path=artifacts_path,
        settings={"provider": provider} if provider else None,
        recipe_id=recipe.id,
        policy_path=policy_path,
        approved=approved,
        offline=offline,
        run_id=run_id,
        schedule_id=schedule_id,
        schedule_values=schedule_values,
        schedule_trigger=schedule_trigger,
        schedule_planned_at=schedule_planned_at,
    )


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("task recipe definition must be a JSON object")
    return value


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


__all__ = [
    "RecipeField",
    "TaskRecipe",
    "TaskRecipeStore",
    "redact_credentials",
    "render_instructions",
    "submit_recipe",
]
