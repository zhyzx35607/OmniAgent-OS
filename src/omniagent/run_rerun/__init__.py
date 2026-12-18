"""Look up the saved inputs for a workflow run that is being rerun."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from ..task_recipes import TaskRecipeStore, redact_credentials

_SENSITIVE_INPUT_NAME = re.compile(
    r"(?:api[_-]?key|access[_-]?token|auth(?:orization)?|credential|"
    r"pass(?:word|phrase)|private[_-]?key|refresh[_-]?token|secret|token)",
    re.I,
)
_TOKEN_METRIC_INPUT_NAME = re.compile(
    r"^(?:(?:prompt|completion|input|output|total|cached|reasoning)[_-]?tokens?|"
    r"tokens?[_-]?(?:count|used|usage|total))$",
    re.I,
)


def is_sensitive_input_name(name: str) -> bool:
    """Return whether an input name identifies a credential or secret."""
    return bool(
        isinstance(name, str)
        and _SENSITIVE_INPUT_NAME.search(name)
        and not _TOKEN_METRIC_INPUT_NAME.fullmatch(name)
    )


def sensitive_input_names(inputs: Mapping[str, Any]) -> list[str]:
    """Return sorted sensitive input names without returning their values."""
    return sorted(name for name in inputs if is_sensitive_input_name(name))


def safe_input_projection(inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Copy input data while omitting sensitive names and redacting credentials."""
    return {
        name: _safe_input_value(value)
        for name, value in inputs.items()
        if isinstance(name, str) and not is_sensitive_input_name(name)
    }


def _safe_input_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_credentials(value)
    if isinstance(value, Mapping):
        return {
            key: _safe_input_value(item)
            for key, item in value.items()
            if not isinstance(key, str) or not is_sensitive_input_name(key)
        }
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return [_safe_input_value(item) for item in value]
    return deepcopy(value)


def resolve_source_run(
    store: TaskRecipeStore, workflow_id: str, source_run_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a same-workflow record and a safe projection of its saved inputs.

    Older history records may not contain inputs. Those records remain visible in
    history, but cannot be used to prefill a new workflow run. Sensitive inputs
    are omitted, while credential-like text in other inputs is redacted.
    """
    for record in store.run_history(workflow_id):
        if record.get("run_id") != source_run_id:
            continue
        inputs = record.get("inputs")
        if not isinstance(inputs, Mapping) or any(
            not isinstance(name, str) for name in inputs
        ):
            raise ValueError("此历史运行未保存可复用的输入参数，无法再次运行。")
        safe_record = dict(record)
        safe_record["inputs"] = safe_input_projection(inputs)
        safe_record["sensitive_input_names"] = sensitive_input_names(inputs)
        return safe_record, safe_input_projection(inputs)
    raise KeyError(source_run_id)


def input_differences(
    original: Mapping[str, Any], current: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Describe the fields whose saved values changed between two runs."""
    original = safe_input_projection(original)
    current = safe_input_projection(current)
    differences = []
    for field in sorted(set(original) | set(current)):
        original_value = original.get(field)
        current_value = current.get(field)
        if field not in original or field not in current or original_value != current_value:
            differences.append(
                {
                    "field": field,
                    "original": deepcopy(original_value),
                    "current": deepcopy(current_value),
                }
            )
    return differences


def relate_run_history(
    history: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Add parent/child links and input changes to a workflow history snapshot."""
    records = [deepcopy(dict(record)) for record in history]
    for record in records:
        inputs = record.get("inputs")
        if isinstance(inputs, Mapping):
            record["sensitive_input_names"] = sensitive_input_names(inputs)
            record["inputs"] = safe_input_projection(inputs)
        elif "inputs" in record:
            record["inputs"] = {}
    by_id = {
        record.get("run_id"): record
        for record in records
        if isinstance(record.get("run_id"), str)
    }
    replays: dict[str, list[str]] = {}
    for record in records:
        source_run_id = record.get("source_run_id")
        run_id = record.get("run_id")
        if (
            isinstance(source_run_id, str)
            and source_run_id in by_id
            and isinstance(run_id, str)
        ):
            replays.setdefault(source_run_id, []).append(run_id)

    for record in records:
        run_id = record.get("run_id")
        record["replay_run_ids"] = sorted(replays.get(run_id, []))
        source_run_id = record.get("source_run_id")
        if isinstance(source_run_id, str) and source_run_id in by_id:
            original_inputs = by_id[source_run_id].get("inputs", {})
            current_inputs = record.get("inputs", {})
            if isinstance(original_inputs, Mapping) and isinstance(
                current_inputs, Mapping
            ):
                record["input_differences"] = input_differences(
                    original_inputs, current_inputs
                )
            else:
                record["input_differences"] = []
    return records


__all__ = [
    "input_differences",
    "is_sensitive_input_name",
    "relate_run_history",
    "resolve_source_run",
    "safe_input_projection",
    "sensitive_input_names",
]
