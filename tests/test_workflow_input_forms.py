from __future__ import annotations

import pytest

from omniagent.workflow_input_forms import (
    WorkflowInputField,
    WorkflowInputOption,
    validate_workflow_input_values,
)


def test_common_input_types_apply_defaults_and_reject_invalid_submissions():
    fields = (
        WorkflowInputField(
            "brief",
            "content",
            "待整理内容",
            "粘贴需要处理的文本。",
            kind="textarea",
            required=True,
        ),
        WorkflowInputField(
            "count", "count", "要点数量", kind="number", default=3
        ),
        WorkflowInputField(
            "style",
            "style",
            "整理方式",
            kind="select",
            default="summary",
            options=(
                WorkflowInputOption("列出要点", "bullets"),
                WorkflowInputOption("写成摘要", "summary"),
            ),
        ),
    )

    assert validate_workflow_input_values(fields, {"brief": "本次内容"}) == {
        "brief": "本次内容",
        "count": 3,
        "style": "summary",
    }
    with pytest.raises(ValueError, match="is required"):
        validate_workflow_input_values(fields, {})
    with pytest.raises(ValueError, match="finite number"):
        validate_workflow_input_values(fields, {"brief": "内容", "count": float("nan")})
    with pytest.raises(ValueError, match="available option"):
        validate_workflow_input_values(
            fields, {"brief": "内容", "style": "unknown"}
        )


def test_legacy_untyped_workflow_fields_remain_readable():
    field = WorkflowInputField.from_dict(
        {"task_id": "input", "name": "topic", "label": "主题"}
    )

    assert field.kind == "json"
    assert not field.required
    assert validate_workflow_input_values((field,), {"input": {"主题": "新品"}}) == {
        "input": {"主题": "新品"}
    }
