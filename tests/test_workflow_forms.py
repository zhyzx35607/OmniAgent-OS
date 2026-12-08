from __future__ import annotations

import pytest

from omniagent.task_recipes import RecipeField
from omniagent.workflow_forms import (
    FormField,
    FormOption,
    WorkflowForm,
    WorkflowFormStore,
    map_form_values,
)


def _recipe_fields():
    return (
        RecipeField("document", "原文"),
        RecipeField("count", "数量", default="2"),
        RecipeField("style", "风格", default="要点"),
    )


def _form():
    return WorkflowForm.create(
        "example-workflow",
        [
            FormField("document", "待整理内容", "粘贴需要处理的文本。", kind="textarea"),
            FormField("count", "要点数量", default=3, kind="number"),
            FormField(
                "style",
                "整理方式",
                default="bullets",
                kind="select",
                options=(FormOption("列出要点", "bullets"), FormOption("写成摘要", "summary")),
            ),
        ],
    )


def test_form_configuration_round_trips_and_checks_existing_workflow_bindings(tmp_path):
    store = WorkflowFormStore(tmp_path / "workflow-forms")
    form = _form()
    store.save(form, _recipe_fields())

    reopened = store.get("example-workflow")
    assert reopened.to_dict() == form.to_dict()
    assert reopened.fields[1].default == "3"
    assert reopened.fields[2].options[1].value == "summary"

    unbound = WorkflowForm.create(
        "example-workflow", [FormField("missing", "不存在的输入")]
    )
    with pytest.raises(ValueError, match="不存在的工作流输入变量"):
        store.save(unbound, _recipe_fields())


def test_form_values_use_defaults_and_map_selected_values_to_recipe_inputs():
    form = _form()

    assert map_form_values(
        form,
        _recipe_fields(),
        {"document": "待处理内容", "count": 5, "style": "summary"},
    ) == {"document": "待处理内容", "count": "5", "style": "summary"}
    assert map_form_values(form, _recipe_fields(), {"document": "另一份内容"}) == {
        "document": "另一份内容",
        "count": "3",
        "style": "bullets",
    }


def test_required_numeric_and_option_inputs_are_validated():
    form = _form()
    recipe_fields = _recipe_fields()

    with pytest.raises(ValueError, match="必填项"):
        map_form_values(form, recipe_fields, {"document": "   "})
    with pytest.raises(ValueError, match="有效数字"):
        map_form_values(form, recipe_fields, {"document": "内容", "count": "NaN"})
    with pytest.raises(ValueError, match="有效选项"):
        map_form_values(form, recipe_fields, {"document": "内容", "style": "not-an-option"})
