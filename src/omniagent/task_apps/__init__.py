"""Reusable task definitions and their small local library."""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFINITION_VERSION = 1
_FIELD_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_APP_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_PLACEHOLDER = re.compile(r"\{\{([A-Za-z][A-Za-z0-9_]*)\}\}")
_CREDENTIAL_VALUE = re.compile(
    r"(?:https?://|\bBearer\s+|\b(?:api[_-]?key|token|secret)\s*[:=])", re.I
)
_SECRET_ASSIGNMENT = re.compile(
    r"(\b(?:api[_-]?key|access[_-]?token|auth(?:orization)?|credential|password|private[_-]?key|refresh[_-]?token|secret|token)\s*[:=]\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
    re.I,
)
_BEARER_SECRET = re.compile(r"\bBearer\s+[^\s,;]+", re.I)
_API_KEY_VALUE = re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{16,}\b", re.I)
_URL_SECRET_PARAMETER = re.compile(
    r"([?&](?:api[_-]?key|access[_-]?token|auth(?:orization)?|password|private[_-]?key|refresh[_-]?token|secret|token)=)[^&#\s]+",
    re.I,
)
_URL_CREDENTIALS = re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@", re.I)
_SENSITIVE_SETTING = re.compile(
    r"(?:api.?key|secret|token|password|authorization|credential|endpoint|base.?url)", re.I
)
_SAFE_EXECUTION_SETTINGS = {
    "provider",
    "model",
    "temperature",
    "top_p",
    "max_tokens",
    "seed",
    "timeout_seconds",
    "response_format",
    "reasoning_effort",
}


@dataclass(frozen=True)
class TaskField:
    """One editable value in a reusable task request."""

    name: str
    label: str
    default: str = ""
    required: bool = True

    def __post_init__(self) -> None:
        if not _FIELD_NAME.fullmatch(self.name):
            raise ValueError(f"invalid task field name: {self.name!r}")
        if not self.label.strip():
            raise ValueError("task field label is required")
        if not isinstance(self.default, str):
            raise ValueError("task field defaults must be text")
        if not isinstance(self.required, bool):
            raise ValueError("task field required must be boolean")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "default": self.default,
            "required": self.required,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> TaskField:
        if set(value) - {"name", "label", "default", "required"}:
            raise ValueError("unknown task field properties")
        return cls(
            name=value["name"],
            label=value["label"],
            default=value.get("default", ""),
            required=value.get("required", True),
        )


@dataclass(frozen=True)
class TaskApp:
    """Editable request template created from a successful task run."""

    id: str
    name: str
    description: str
    request_template: str
    fields: tuple[TaskField, ...]
    execution_settings: Mapping[str, Any]
    source_run_id: str | None = None
    version: int = DEFINITION_VERSION

    def __post_init__(self) -> None:
        if not _APP_ID.fullmatch(self.id):
            raise ValueError("task app id must be a simple non-empty identifier")
        if not self.name.strip():
            raise ValueError("task app name is required")
        if not isinstance(self.request_template, str) or not self.request_template.strip():
            raise ValueError("task app request template is required")
        if self.version != DEFINITION_VERSION:
            raise ValueError("unsupported task app definition version")
        names = [field.name for field in self.fields]
        if len(names) != len(set(names)):
            raise ValueError("task field names must be unique")
        used = set(_PLACEHOLDER.findall(self.request_template))
        if used != set(names):
            missing = set(names) - used
            unknown = used - set(names)
            details = []
            if missing:
                details.append(f"unused fields: {', '.join(sorted(missing))}")
            if unknown:
                details.append(f"undefined fields: {', '.join(sorted(unknown))}")
            raise ValueError("invalid task request template (" + "; ".join(details) + ")")
        object.__setattr__(
            self, "execution_settings", _safe_execution_settings(self.execution_settings)
        )

    @classmethod
    def from_run(
        cls,
        *,
        name: str,
        run_id: str,
        request: str,
        fields: list[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
        execution_settings: Mapping[str, Any] | None = None,
        description: str = "",
    ) -> TaskApp:
        """Replace selected request text with named fields, preserving defaults."""
        if not run_id:
            raise ValueError("source successful run id is required")
        if isinstance(fields, Mapping):
            rows = [{**dict(value), "name": name_} for name_, value in fields.items()]
        else:
            rows = [dict(value) for value in fields]
        template = request
        definitions = []
        for row in rows:
            field_name = row["name"]
            source = row.get("source", row.get("default"))
            if not isinstance(source, str) or not source:
                raise ValueError(f"field {field_name!r} needs non-empty source text to replace")
            if source not in template:
                raise ValueError(f"field source text for {field_name!r} was not found in request")
            template = template.replace(source, "{{" + field_name + "}}", 1)
            definitions.append(
                TaskField(
                    name=field_name,
                    label=row.get("label", field_name.replace("_", " ").title()),
                    default=row.get("default", source),
                    required=row.get("required", True),
                )
            )
        return cls(
            id=uuid.uuid4().hex,
            name=name,
            description=description,
            request_template=template,
            fields=tuple(definitions),
            execution_settings=_safe_execution_settings(execution_settings or {}),
            source_run_id=run_id,
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> TaskApp:
        allowed = {
            "version",
            "id",
            "name",
            "description",
            "request_template",
            "fields",
            "execution_settings",
            "source_run_id",
        }
        if set(value) - allowed:
            raise ValueError("unknown task app definition properties")
        if value.get("version") != DEFINITION_VERSION:
            raise ValueError("unsupported task app definition version")
        return cls(
            id=value["id"],
            name=value["name"],
            description=value.get("description", ""),
            request_template=value["request_template"],
            fields=tuple(TaskField.from_dict(item) for item in value["fields"]),
            execution_settings=value.get("execution_settings", {}),
            source_run_id=value.get("source_run_id"),
            version=value["version"],
        )

    def to_dict(self) -> dict[str, Any]:
        """Return only the portable definition, never run history or provider secrets."""
        return {
            "version": self.version,
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "request_template": self.request_template,
            "fields": [field.to_dict() for field in self.fields],
            "execution_settings": dict(self.execution_settings),
            "source_run_id": self.source_run_id,
        }

    def to_export_dict(self) -> dict[str, Any]:
        """Return a portable definition with secret-like text redacted."""
        return _redact_export_value(self.to_dict())

    def render(self, values: Mapping[str, str] | None = None) -> str:
        return render_request(self, values or {})


def render_request(app: TaskApp, values: Mapping[str, str]) -> str:
    """Render a fresh request using submitted values and field defaults."""
    known = {field.name for field in app.fields}
    unknown = set(values) - known
    if unknown:
        raise ValueError(f"unknown task fields: {', '.join(sorted(unknown))}")
    rendered: dict[str, str] = {}
    for field in app.fields:
        value = values.get(field.name, field.default)
        if not isinstance(value, str):
            raise ValueError(f"task field {field.name!r} must be text")
        if field.required and not value.strip():
            raise ValueError(f"task field {field.name!r} is required")
        rendered[field.name] = value
    return _PLACEHOLDER.sub(lambda match: rendered[match.group(1)], app.request_template)


class TaskAppStore:
    """JSON-backed definitions and local app run history."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.apps_dir = self.root / "apps"
        self.history_dir = self.root / "history"
        self.apps_dir.mkdir(parents=True, exist_ok=True)
        self.history_dir.mkdir(parents=True, exist_ok=True)

    def save(self, app: TaskApp) -> TaskApp:
        _write_json(self._definition_path(app.id), app.to_dict())
        return app

    def get(self, app_id: str) -> TaskApp:
        return TaskApp.from_dict(_read_json(self._definition_path(app_id)))

    def list(self) -> list[TaskApp]:
        return [self.get(path.stem) for path in sorted(self.apps_dir.glob("*.json"))]

    def export_definition(self, app_id: str, path: str | Path) -> Path:
        destination = Path(path)
        _write_json(destination, self.get(app_id).to_export_dict())
        return destination

    def import_definition(self, path: str | Path) -> TaskApp:
        app = TaskApp.from_dict(_read_json(Path(path)))
        if self._definition_path(app.id).exists():
            app = TaskApp(
                id=uuid.uuid4().hex,
                name=app.name,
                description=app.description,
                request_template=app.request_template,
                fields=app.fields,
                execution_settings=app.execution_settings,
                source_run_id=app.source_run_id,
            )
        return self.save(app)

    def record_run(self, app_id: str, record: Mapping[str, Any]) -> None:
        """Append the visible run summary and artifact references to local history."""
        self.get(app_id)  # Reject history records for an unknown app.
        allowed = {"run_id", "status", "created_at", "request", "output", "artifacts"}
        summary = {key: record[key] for key in allowed if key in record}
        if not summary.get("run_id"):
            raise ValueError("task app run history needs a run id")
        summary.setdefault("created_at", datetime.now(UTC).isoformat())
        # Round-trip through JSON so history stays portable and cannot retain live objects.
        summary = json.loads(json.dumps(summary, sort_keys=True, allow_nan=False))
        path = self._history_path(app_id)
        with path.open("a", encoding="utf-8") as output:
            output.write(json.dumps(summary, sort_keys=True, separators=(",", ":")) + "\n")

    def run_history(self, app_id: str) -> list[dict[str, Any]]:
        self.get(app_id)
        path = self._history_path(app_id)
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    def _definition_path(self, app_id: str) -> Path:
        if not _APP_ID.fullmatch(app_id):
            raise ValueError("invalid task app id")
        return self.apps_dir / (app_id + ".json")

    def _history_path(self, app_id: str) -> Path:
        self._definition_path(app_id)
        return self.history_dir / (app_id + ".jsonl")


def _safe_execution_settings(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Keep portable generation settings while dropping credentials and provider internals."""
    safe = {}
    for key, value in settings.items():
        if key not in _SAFE_EXECUTION_SETTINGS:
            continue
        if key == "response_format" and isinstance(value, (dict, list)):
            value = _safe_response_value(value)
        elif not isinstance(value, (str, int, float, bool, type(None))):
            raise ValueError(f"execution setting {key!r} must be JSON data")
        if isinstance(value, str) and _CREDENTIAL_VALUE.search(value):
            continue
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"execution setting {key!r} must be finite")
        safe[key] = value
    return safe


def _safe_response_value(value: Any) -> Any:
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("response_format object keys must be text")
        return {
            key: _safe_response_value(item)
            for key, item in value.items()
            if not _SENSITIVE_SETTING.search(key)
        }
    if isinstance(value, list):
        return [_safe_response_value(item) for item in value]
    if isinstance(value, str):
        secret_pattern = r"\bBearer\s+|\b(?:api[_-]?key|token|secret)\s*[:=]"
        return "[redacted]" if re.search(secret_pattern, value, re.I) else value
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise ValueError("response_format must contain finite JSON data")


def _redact_export_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            _redact_export_value(key): _redact_export_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_export_value(item) for item in value]
    if not isinstance(value, str):
        return value
    value = _SECRET_ASSIGNMENT.sub(r"\1[redacted]", value)
    value = _BEARER_SECRET.sub("Bearer [redacted]", value)
    value = _API_KEY_VALUE.sub("[redacted]", value)
    value = _URL_SECRET_PARAMETER.sub(r"\1[redacted]", value)
    return _URL_CREDENTIALS.sub(r"\1[redacted]@", value)


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("task app definition must be a JSON object")
    return value


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


__all__ = ["TaskApp", "TaskAppStore", "TaskField", "render_request"]
