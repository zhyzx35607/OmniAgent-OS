"""Look up the saved inputs for a workflow run that is being rerun."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from ..task_recipes import TaskRecipeStore


def resolve_source_run(
    store: TaskRecipeStore, workflow_id: str, source_run_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a same-workflow history record and a copy of its saved inputs.

    Older history records may not contain inputs. Those records remain visible in
    history, but cannot be used to prefill a new workflow run.
    """
    for record in store.run_history(workflow_id):
        if record.get("run_id") != source_run_id:
            continue
        inputs = record.get("inputs")
        if not isinstance(inputs, Mapping) or any(
            not isinstance(name, str) for name in inputs
        ):
            raise ValueError("此历史运行未保存可复用的输入参数，无法再次运行。")
        return dict(record), dict(inputs)
    raise KeyError(source_run_id)


def input_differences(
    original: Mapping[str, Any], current: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Describe the fields whose saved values changed between two runs."""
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
