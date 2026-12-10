"""Create reusable task workflows from successful runs."""

from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..execution_engine import TaskGraph, TaskSpec
from ..task_recipes import RecipeField, TaskRecipe, TaskRecipeStore

if TYPE_CHECKING:
    from ..folder_tasks.manager import FolderTaskManager


DEFINITION_VERSION = 1
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_FIELD_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,127}$")


@dataclass(frozen=True)
class WorkflowInputField:
    """A task input that users may replace when running a saved workflow."""

    task_id: str
    name: str
    label: str

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("workflow input task_id is required")
        if not isinstance(self.name, str) or not _FIELD_NAME.fullmatch(self.name):
            raise ValueError("workflow input name must be a simple identifier")
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError("workflow input label is required")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> WorkflowInputField:
        if not isinstance(value, Mapping):
            raise ValueError("each workflow input field must be an object")
        return cls(task_id=value.get("task_id"), name=value.get("name"),
                   label=value.get("label"))

    def to_dict(self) -> dict[str, str]:
        return {"task_id": self.task_id, "name": self.name, "label": self.label}


@dataclass(frozen=True)
class RunWorkflowDefinition:
    """Editable, persistent definition copied from a completed run-replay graph."""

    id: str
    name: str
    description: str
    source_run_id: str
    max_concurrency: int
    tasks: tuple[TaskSpec, ...]
    input_fields: tuple[WorkflowInputField, ...] = ()
    schema_version: int = DEFINITION_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _IDENTIFIER.fullmatch(self.id):
            raise ValueError("workflow id must be a simple non-empty identifier")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("workflow name is required")
        if not isinstance(self.description, str):
            raise ValueError("workflow description must be text")
        if not isinstance(self.source_run_id, str) or not self.source_run_id.strip():
            raise ValueError("source run id is required")
        if (isinstance(self.max_concurrency, bool) or
                not isinstance(self.max_concurrency, int) or self.max_concurrency < 1):
            raise ValueError("max_concurrency must be a positive integer")
        if self.schema_version != DEFINITION_VERSION:
            raise ValueError("unsupported workflow definition version")
        graph = TaskGraph(self.id, self.tasks)
        if not isinstance(self.input_fields, tuple) or not all(
            isinstance(field, WorkflowInputField) for field in self.input_fields
        ):
            raise ValueError("input_fields must contain workflow input fields")
        task_ids = {task.task_id for task in graph.tasks}
        field_tasks = [field.task_id for field in self.input_fields]
        field_names = [field.name for field in self.input_fields]
        if unknown := set(field_tasks) - task_ids:
            raise ValueError(f"workflow input references unknown task {sorted(unknown)[0]!r}")
        if len(field_tasks) != len(set(field_tasks)):
            raise ValueError("each task can have at most one workflow input field")
        if len(field_names) != len(set(field_names)):
            raise ValueError("workflow input names must be unique")

    @classmethod
    def from_successful_run(
        cls,
        record: Mapping[str, Any],
        *,
        name: str,
        description: str = "",
        workflow_id: str | None = None,
        input_fields: Sequence[Mapping[str, Any]] = (),
    ) -> RunWorkflowDefinition:
        """Copy a succeeded run-replay record without inventing unrecorded steps."""
        if not isinstance(record, Mapping):
            raise ValueError("run record must be an object")
        if record.get("schema_version") != 1:
            raise ValueError("unsupported run record version")
        if record.get("status") != "succeeded":
            raise ValueError("only a fully succeeded run can become a workflow")
        run_id = record.get("run_id")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run record has no run id")
        raw_workflow = record.get("workflow")
        if not isinstance(raw_workflow, Mapping):
            raise ValueError("run record has no workflow definition")
        graph = TaskGraph.from_dict({
            "schema_version": raw_workflow.get("schema_version"),
            "id": raw_workflow.get("id"),
            "tasks": raw_workflow.get("tasks"),
        })
        if not graph.tasks:
            raise ValueError("run workflow must contain at least one task")
        concurrency = raw_workflow.get("max_concurrency", 1)
        if (isinstance(concurrency, bool) or not isinstance(concurrency, int)
                or concurrency < 1):
            raise ValueError("run workflow max_concurrency must be a positive integer")
        steps = record.get("steps")
        if not isinstance(steps, Mapping):
            raise ValueError("successful run record has no completed steps")
        for task in graph.tasks:
            step = steps.get(task.task_id)
            if (not isinstance(step, Mapping) or step.get("status") != "succeeded"
                    or not isinstance(step.get("output_ref"), Mapping)):
                raise ValueError(f"run record is missing the successful output for {task.task_id}")
        return cls(
            id=workflow_id or uuid.uuid4().hex,
            name=name,
            description=description,
            source_run_id=run_id,
            max_concurrency=concurrency,
            tasks=graph.tasks,
            input_fields=tuple(WorkflowInputField.from_dict(field) for field in input_fields),
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> RunWorkflowDefinition:
        if not isinstance(value, Mapping):
            raise ValueError("workflow definition must be an object")
        graph = TaskGraph.from_dict({
            "schema_version": value.get("schema_version"),
            "id": value.get("id"),
            "tasks": value.get("tasks"),
        })
        return cls(
            id=value["id"],
            name=value["name"],
            description=value.get("description", ""),
            source_run_id=value["source_run_id"],
            max_concurrency=value.get("max_concurrency", 1),
            tasks=graph.tasks,
            input_fields=tuple(
                WorkflowInputField.from_dict(field)
                for field in value.get("input_fields", [])
            ),
            schema_version=value.get("schema_version"),
        )

    def to_dict(self) -> dict[str, Any]:
        # This has the same task shape consumed by run-replay, with user-facing metadata added.
        return {
            "schema_version": self.schema_version,
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "source_run_id": self.source_run_id,
            "max_concurrency": self.max_concurrency,
            "tasks": [task.to_dict() for task in self.tasks],
            "input_fields": [field.to_dict() for field in self.input_fields],
        }

    def as_run_replay_workflow(self) -> dict[str, Any]:
        """Return a definition directly executable by the run-replay engine."""
        return {
            "schema_version": self.schema_version,
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "source_run_id": self.source_run_id,
            "max_concurrency": self.max_concurrency,
            "tasks": [task.to_dict() for task in self.tasks],
            "input_fields": [field.to_dict() for field in self.input_fields],
        }

    def graph_with_values(self, values: Mapping[str, Any] | None = None) -> TaskGraph:
        """Build the saved graph with runtime values applied to declared fields."""
        if values is None:
            values = {}
        if not isinstance(values, Mapping) or any(not isinstance(key, str) for key in values):
            raise ValueError("workflow values must be an object keyed by task id")
        allowed = {field.task_id for field in self.input_fields}
        unknown = set(values) - allowed
        if unknown:
            task_id = sorted(unknown)[0]
            raise ValueError(f"workflow value references an unconfigured task {task_id!r}")

        from ..run_replay.runner import canonical_json

        for value in values.values():
            canonical_json(value)
        tasks = tuple(
            TaskSpec(
                task.task_id,
                task.depends_on,
                task.required_capabilities,
                task.deadline_seconds,
                task.max_attempts,
                {**task.payload, "input": values[task.task_id]}
                if task.task_id in values else task.payload,
            )
            for task in self.tasks
        )
        return TaskGraph(self.id, tasks)


class RunWorkflowStore:
    """File-backed definitions for DAGs captured from run-replay executions."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.definitions = self.root / "definitions"
        self.definitions.mkdir(parents=True, exist_ok=True)

    def save(self, definition: RunWorkflowDefinition) -> RunWorkflowDefinition:
        if not isinstance(definition, RunWorkflowDefinition):
            raise ValueError("definition must be a RunWorkflowDefinition")
        target = self._path(definition.id)
        payload = json.dumps(definition.to_dict(), ensure_ascii=False, indent=2,
                             sort_keys=True, allow_nan=False) + "\n"
        fd, temporary = tempfile.mkstemp(prefix=f".{definition.id}.", dir=self.definitions)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return definition

    def get(self, workflow_id: str) -> RunWorkflowDefinition:
        try:
            value = json.loads(self._path(workflow_id).read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise KeyError(workflow_id) from error
        return RunWorkflowDefinition.from_dict(value)

    def list(self) -> list[RunWorkflowDefinition]:
        return [self.get(path.stem) for path in sorted(self.definitions.glob("*.json"))]

    def _path(self, workflow_id: str) -> Path:
        if not isinstance(workflow_id, str) or not _IDENTIFIER.fullmatch(workflow_id):
            raise ValueError("workflow id must be a simple non-empty identifier")
        return self.definitions / f"{workflow_id}.json"


def create_run_from_workflow(
    definition: RunWorkflowDefinition,
    *,
    runs: str | Path,
    artifacts: str | Path,
    values: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a saved definition as a new run, applying declared input values."""
    if not isinstance(definition, RunWorkflowDefinition):
        raise ValueError("definition must be a RunWorkflowDefinition")
    from ..artifact_store import FileArtifactStore
    from ..run_replay.runner import (
        _record_outcomes,
        _run_graph,
        _runs_dir,
        _save_step_artifacts,
        _summary,
        _validate_operations,
        _write_record,
    )

    graph = definition.graph_with_values(values)
    _validate_operations(graph.tasks)
    outcomes = _run_graph(graph, definition.max_concurrency)
    run_id = uuid.uuid4().hex
    saved_steps = _save_step_artifacts(
        FileArtifactStore(artifacts), graph, run_id, outcomes,
        source_run_id=None, boundary_step=None,
    )
    record = {
        "schema_version": DEFINITION_VERSION,
        "run_id": run_id,
        "kind": "original",
        "workflow_id": definition.id,
        "source_run_id": None,
        "boundary_step": None,
        "status": outcomes["status"],
        "workflow": definition.as_run_replay_workflow() | {
            "tasks": [task.to_dict() for task in graph.tasks],
        },
        "input_overrides": dict(values or {}),
        "outcomes": _record_outcomes(outcomes),
        "steps": saved_steps,
        "reused_steps": [],
        "executed_steps": list(graph.topological_order()),
        "artifact_scopes": [run_id],
    }
    _write_record(_runs_dir(runs) / f"{run_id}.json", record)
    return _summary(record)


def create_recipe_from_run(
    manager: FolderTaskManager,
    store: TaskRecipeStore,
    *,
    run_id: str,
    document_id: str,
    name: str,
    description: str = "",
    variable_fields: Sequence[Mapping[str, Any]] = (),
    attachment_fields: Sequence[Mapping[str, Any]] = (),
) -> TaskRecipe:
    """Save a successful run's instruction as an editable task workflow.

    Only explicitly selected instruction text becomes a variable. Source file
    contents and paths are deliberately left in the run and are not copied into
    the reusable workflow definition.
    """
    source = manager.reusable_source(run_id, document_id)
    recipe = TaskRecipe.from_task(
        name=name,
        description=description,
        instructions=source["instruction"].strip(),
        fields=variable_fields,
    )

    attachment_definitions = []
    attachment_instructions = []
    for row in attachment_fields:
        if not isinstance(row, Mapping):
            raise ValueError("each attachment field must be an object")
        field = RecipeField(
            name=row.get("name"),
            label=row.get("label"),
            default="",
            required=row.get("required", True),
            kind="attachment",
        )
        attachment_definitions.append(field)
        attachment_instructions.append(f"{field.label}:\n{{{{{field.name}}}}}")

    if attachment_instructions:
        recipe = TaskRecipe.create(
            name=name,
            description=description,
            instruction_template=(
                recipe.instruction_template
                + "\n\n"
                + "\n\n".join(attachment_instructions)
            ),
            fields=(*recipe.fields, *attachment_definitions),
        )

    return store.save(recipe)


__all__ = ["RunWorkflowDefinition", "RunWorkflowStore", "WorkflowInputField",
           "create_recipe_from_run", "create_run_from_workflow"]
