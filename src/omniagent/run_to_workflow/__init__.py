"""Create reusable task workflows from successful file-task runs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ..task_recipes import RecipeField, TaskRecipe, TaskRecipeStore

if TYPE_CHECKING:
    from ..folder_tasks.manager import FolderTaskManager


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


__all__ = ["create_recipe_from_run"]
