"""Look up the saved inputs for a workflow run that is being rerun."""

from __future__ import annotations

from collections.abc import Mapping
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
